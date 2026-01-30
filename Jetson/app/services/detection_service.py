import random
import logging
import json
from datetime import datetime
import os
import time
import subprocess
import shutil
import cv2
import torch
from ultralytics import YOLO
from app.services.mqtt_service import mqtt_service
from app.services.storage_service import storage_service
from app.core.config import settings
from pathlib import Path

logging.basicConfig(
    level=logging.INFO, # INFO 레벨 이상의 모든 로그를 표시 (DEBUG < INFO < WARNING < ERROR)
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)

class DetectionService:
    def __init__(self):
        # AI 모델 및 탐지 설정
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        try:
            model_path = os.path.join(os.getcwd(), settings.AI_MODEL_PATH)
            self.model = YOLO(model_path).to(self.device)
            self.class_names = self.model.names
            logger.info(f"✅ YOLO model loaded: {settings.AI_MODEL_PATH}")
        except Exception as e:
            logger.error(f"❌ Failed to load YOLO model: {e}")
            self.model = None

        self.is_monitoring = False
        self.is_recording = False
        self.current_video_path = None

        current_file = Path(__file__).resolve()
        self.project_root = current_file.parent.parent.parent
        self.base_dir = self.project_root / "data"
        self.screenshot_dir = self.base_dir / "screenshots"
        self.video_dir = self.base_dir / "videos"

        # 3. 폴더 생성 및 권한 확인 (방어 코드 추가)
        try:
            self.screenshot_dir.mkdir(parents=True, exist_ok=True)
            self.video_dir.mkdir(parents=True, exist_ok=True)
            
            # 쓰기 권한 확인
            if not os.access(self.base_dir, os.W_OK):
                logger.error(f"❌ Media directory is not writable: {self.base_dir}")
        except Exception as e:
            logger.error(f"❌ Failed to create media directories: {e}")

        logger.info(f"📁 Media paths initialized: {self.video_dir}")

        # OpenCV 관련
        self.cap = None
        self.writer = None
        self.frame_width = 640
        self.frame_height = 480

    def start_monitoring(self):
        """카메라 스트림 모니터링을 시작합니다."""
        self.cap = cv2.VideoCapture(0)  # 기본 카메라 연결
        if not self.cap.isOpened():
            logger.error("❌ 카메라를 열 수 없습니다.")
            return

        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.frame_width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.frame_height)
        
        self.is_monitoring = True
        logger.info("📸 Camera monitoring started using OpenCV.")

    def stop_monitoring(self):
        """모니터링 중지 및 자원 해제"""
        self.is_monitoring = False
        if self.is_recording:
            self._stop_recording()
            
        if self.cap:
            self.cap.release()
            self.cap = None
        logger.info("🛑 Camera monitoring stopped.")

    def process_frame(self):
        """카메라에서 프레임을 읽고 YOLO를 사용하여 탐지 여부를 판단합니다."""
        if not self.is_monitoring or self.cap is None or self.model is None:
            return None

        ret, frame = self.cap.read()
        if not ret:
            logger.warning("⚠️ 프레임을 읽어오지 못했습니다.")
            return None

        # 프레임 분석 및 어노테이션
        annotated_frame, detections = self._annotate_frame(frame)

        # 탐지된 경우 처리
        if detections:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            logger.info(f"🎯 [DETECTION] {len(detections)} objects detected! Threshold: {settings.AI_CONFIDENCE_THRESHOLD}")

            # 스크린샷 저장
            screenshot_path = self.screenshot_dir / f"detect_{timestamp}.jpg"
            cv2.imwrite(str(screenshot_path), annotated_frame)
            logger.info(f"📸 [SCREENSHOT] Saved: {screenshot_path}")
            
            # 녹화 시작 (첫 번째 프레임 포함하여 전달)
            video_url = self._start_recording(timestamp, initial_frame=annotated_frame)
            
            # 클라우드 업로드
            screenshot_url = storage_service.upload_file(screenshot_path)

            detection_data = {
                "timestamp": datetime.now().isoformat(),
                "objects": [{"type": d["class"], "confidence": d["conf"]} for d in detections],
                "status": "detected",
                "robot_id": settings.ROBOT_ID,
                "screenshot_url": screenshot_url,
                "video_url": video_url,
                "note": f"AI-based detection with {len(detections)} objects"
            }
            
            self._publish_detection(detection_data)
            return detection_data

        return None

    def _annotate_frame(self, frame, is_recording=False):
        """프레임에 YOLO 탐지 결과를 그려서 반환합니다."""
        # YOLOv8 추론
        results = self.model(frame, conf=settings.AI_CONFIDENCE_THRESHOLD, verbose=False)
        
        detections = []
        annotated_frame = frame.copy()
        
        for result in results:
            boxes = result.boxes.xyxy.cpu().numpy()
            confs = result.boxes.conf.cpu().numpy()
            classes = result.boxes.cls.cpu().numpy()
            
            for box, conf, cls in zip(boxes, confs, classes):
                det = {
                    "box": box,
                    "conf": float(conf),
                    "class": self.class_names[int(cls)]
                }
                detections.append(det)
                
                # 바운딩 박스 및 라벨 그리기
                x1, y1, x2, y2 = det["box"]
                label = f"{det['class']} {det['conf']:.2f}"
                cv2.rectangle(annotated_frame, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 2)
                cv2.putText(annotated_frame, label, (int(x1), int(y1) - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)
        
        # 녹화 중일 때만 좌측 상단에 REC 표시 (박스가 그려지는 중인지 확인용)
        if is_recording:
            cv2.circle(annotated_frame, (20, 20), 5, (0, 0, 255), -1)
            cv2.putText(annotated_frame, "REC AI", (30, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)

        return annotated_frame, detections

    def _start_recording(self, timestamp, initial_frame=None):
        """녹화 시작: 실제 카메라 프레임을 FPS에 맞춰 10초간 기록"""
        file_path = os.path.join(self.video_dir, f"record_{timestamp}.mp4")
        self.current_video_path = file_path
        
        fps = 20.0
        frame_duration = 1.0 / fps # 프레임당 필요한 시간 (0.05초)
        
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        self.writer = cv2.VideoWriter(file_path, fourcc, fps, (self.frame_width, self.frame_height))
        logger.info(f"🎥 [RECORDING] 5초간 시작됨 (AI 어노테이션 포함): {file_path}")
        
        # 첫 번째 프레임(이미 탐지된 프레임) 쓰기
        if initial_frame is not None:
            if initial_frame.shape[1] != self.frame_width or initial_frame.shape[0] != self.frame_height:
                initial_frame = cv2.resize(initial_frame, (self.frame_width, self.frame_height))
            self.writer.write(initial_frame)

        frames_to_record = int(fps * 5) - (1 if initial_frame is not None else 0)
        try:
            for i in range(frames_to_record):
                loop_start = time.time()
                
                # 1. 카메라에서 새로운 프레임 읽기
                ret, frame = self.cap.read()
                if not ret:
                    break
                
                # 2. 크기 맞추기
                if frame.shape[1] != self.frame_width or frame.shape[0] != self.frame_height:
                    frame = cv2.resize(frame, (self.frame_width, self.frame_height))
                
                # 3. 실시간 분석 및 어노테이션
                # (녹화 중에도 매 프레임 YOLO를 돌려 박스를 그립니다)
                annotated_frame, dets = self._annotate_frame(frame, is_recording=True)
                
                # 4. 프레임 쓰기
                self.writer.write(annotated_frame)
                
                if i % 20 == 0:
                    logger.info(f"🎥 Recording... {i}/{frames_to_record} frames (Last frame dets: {len(dets)})")

                # 5. FPS 유지를 위한 지연 시간 계산
                elapsed = time.time() - loop_start
                wait_time = max(0, frame_duration - elapsed)
                time.sleep(wait_time)
            logger.info(f"✅ 5초 녹화 완료.")
        
        except Exception as e:
            logger.error(f"🔥 녹화 중 에러: {e}")
        finally:
            video_url = self._stop_recording()
        return video_url

    def convert_for_web(self, input_file, output_file):
        """Web 재생을 위해 영상을 H.264 코덱으로 변환합니다."""
        command = [
            'ffmpeg', '-y',
            '-i', input_file,
            '-c:v', 'libx264',
            '-crf', '23',            # 화질 설정 (18-28 사이, 낮을수록 고화질)
            '-pix_fmt', 'yuv420p',
            '-c:a', 'aac',
            '-movflags', '+faststart',
            output_file
        ]
    
        try:
            logger.info(f"🔄 웹 재생용으로 변환 시작: {input_file} -> {output_file}")
            subprocess.run(command, check=True, capture_output=True)
            logger.info(f"✅ 변환 완료: {output_file}")
            return True
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode() if e.stderr else str(e)
            logger.error(f"❌ 변환 중 오류 발생: {stderr}")
            return False
        except Exception as e:
            logger.error(f"❌ 변환 중 예외 발생: {e}")
            return False

    def _stop_recording(self):
        """녹화 중지 -> H.264 변환 -> 클라우드 업로드"""
        if self.writer:
            self.writer.release()
            self.writer = None
        
        time.sleep(1.0) # 파일 쓰기 완료 대기
        
        if not self.current_video_path:
            logger.warning("⚠️ 중지할 녹화 경로가 없습니다.")
            return None
            
        raw_path = os.path.abspath(self.current_video_path)
        web_path = raw_path.replace(".mp4", "_web.mp4")
        video_url = None

        if os.path.exists(raw_path) and os.path.getsize(raw_path) > 0:
            if self.convert_for_web(raw_path, web_path):
                if os.path.exists(web_path) and os.path.getsize(web_path) > 0:
                    video_url = storage_service.upload_file(web_path)
                    os.remove(raw_path)
                    os.remove(web_path)
                else:
                    logger.error("❌ 변환된 파일이 없거나 비어 있습니다. 원본 업로드.")
                    video_url = storage_service.upload_file(raw_path)
            else:
                logger.error("❌ 변환 실패. 원본 업로드 시도.")
                video_url = storage_service.upload_file(raw_path)
        elif os.path.exists(raw_path):
            logger.warning(f"⚠️ 원본 파일이 비어 있습니다 (0 bytes): {raw_path}")
            os.remove(raw_path)
        else:
            logger.error(f"❌ 원본 비디오 파일을 찾을 수 없습니다: {raw_path}")

        self.current_video_path = None
        return video_url

    def _publish_detection(self, data):
        """탐지 결과를 MQTT로 발행"""
        topic = settings.TOPIC_DETECTION
        payload = json.dumps(data)
        mqtt_service.publish(topic, payload)

detection_service = DetectionService()
