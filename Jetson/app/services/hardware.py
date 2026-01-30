import logging
import platform

logger = logging.getLogger(__name__)

class HardwareService:
    def __init__(self):
        self.is_jetson = platform.machine() == "aarch64" 
        if self.is_jetson:
            logger.info("✅ Jetson Nano environment detected.")
        else:
            logger.info("ℹ️ Non-Jetson environment. Hardware simulation mode active.")

    def move_robot(self, direction: str, speed: float = 0.5):
        """로봇 이동 및 카메라 회전 제어 (시뮬레이션)"""
        logger.info(f"[HARDWARE] Moving {direction} at speed {speed}")

    def get_battery_level(self):
        """배터리 잔량 시뮬레이션"""
        return 100

hardware_service = HardwareService()
