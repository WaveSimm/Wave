"""XPT2046 Touch module with PENIRQ release detection and coordinate correction."""
from time import sleep
from micropython import const  # type: ignore

class Touch(object):
    # Command constants
    GET_X = const(0b11010000)
    GET_Y = const(0b10010000)

    def __init__(self, spi, cs, int_pin=None,
                 width=240, height=320,
                 x_min=100, x_max=1962, y_min=100, y_max=1900):
        self.spi = spi
        self.cs = cs
        self.cs.init(self.cs.OUT, value=1)
        self.rx_buf = bytearray(3)
        self.tx_buf = bytearray(3)
        self.width = width
        self.height = height

        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max
        self.x_multiplier = width / (x_max - x_min)
        self.x_add = x_min * -self.x_multiplier
        self.y_multiplier = height / (y_max - y_min)
        self.y_add = y_min * -self.y_multiplier

        self.int_pin = int_pin  # PENIRQ 핀 (터치 눌림 LOW, 떼면 HIGH)

    def normalize(self, x, y):
        """원시 터치 좌표를 화면 좌표로 변환"""
        x = int(self.x_multiplier * x + self.x_add)
        y = int(self.y_multiplier * y + self.y_add)
        return x, y

    def raw_touch(self):
        """Read raw X,Y with PENIRQ release detection."""
        # PENIRQ가 HIGH면 터치 없음
        if self.int_pin is not None and self.int_pin.value() == 1:
            return None

        x = self.send_command(self.GET_X)
        y = self.send_command(self.GET_Y)
        if self.x_min <= x <= self.x_max and self.y_min <= y <= self.y_max:
            return (x, y)
        else:
            return None

    def send_command(self, command):
        """SPI 명령 전송 및 응답 수신"""
        self.tx_buf[0] = command
        self.cs(0)
        self.spi.write_readinto(self.tx_buf, self.rx_buf)
        self.cs(1)
        return (self.rx_buf[1] << 4) | (self.rx_buf[2] >> 4)

    def get_touch(self):
        """
        raw_touch()로 원시 좌표를 읽고,
        normalize()로 화면 좌표로 변환하여 반환합니다.
        터치스크린 하드웨어 특성에 맞게 X,Y 좌표를 교환합니다.
        """
        raw = self.raw_touch()
        if raw is None:
            return None
        
        # 원시 좌표를 화면 좌표로 변환
        x, y = self.normalize(raw[0], raw[1])
        
        # 터치스크린 하드웨어 특성에 맞게 X,Y 교환
        # 하드웨어에서 X축과 Y축이 바뀌어 연결되어 있음
        return (y, x)  # X와 Y를 교환하여 반환
    
    def get_touch_no_swap(self):
        """
        좌표 교환 없이 터치 좌표 반환 (디버깅용)
        """
        raw = self.raw_touch()
        if raw is None:
            return None
        
        # 원시 좌표를 화면 좌표로 변환 (교환 없음)
        x, y = self.normalize(raw[0], raw[1])
        return (x, y)
    
    def calibrate_touch(self, raw_coords_list, screen_coords_list):
        """
        터치 보정을 위한 함수
        raw_coords_list: [(raw_x1, raw_y1), (raw_x2, raw_y2), ...]
        screen_coords_list: [(screen_x1, screen_y1), (screen_x2, screen_y2), ...]
        """
        if len(raw_coords_list) != len(screen_coords_list) or len(raw_coords_list) < 2:
            print("보정을 위해서는 최소 2개의 좌표 쌍이 필요합니다.")
            return False
        
        # 간단한 선형 보정 (2점 보정)
        raw_x1, raw_y1 = raw_coords_list[0]
        raw_x2, raw_y2 = raw_coords_list[1]
        screen_x1, screen_y1 = screen_coords_list[0]
        screen_x2, screen_y2 = screen_coords_list[1]
        
        # 새로운 보정값 계산
        if raw_x2 != raw_x1 and raw_y2 != raw_y1:
            self.x_min = raw_x1
            self.x_max = raw_x2
            self.y_min = raw_y1
            self.y_max = raw_y2
            
            self.x_multiplier = (screen_x2 - screen_x1) / (raw_x2 - raw_x1)
            self.x_add = screen_x1 - raw_x1 * self.x_multiplier
            self.y_multiplier = (screen_y2 - screen_y1) / (raw_y2 - raw_y1)
            self.y_add = screen_y1 - raw_y1 * self.y_multiplier
            
            print(f"터치 보정 완료:")
            print(f"X 범위: {self.x_min} ~ {self.x_max}")
            print(f"Y 범위: {self.y_min} ~ {self.y_max}")
            return True
        else:
            print("보정 실패: 좌표값이 동일합니다.")
            return False