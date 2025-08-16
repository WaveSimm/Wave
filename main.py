# logger_sensor_touch_async_claude_01.py (최적화된 버전)
"""
ESP32 기반 터치스크린 데이터 로거
- 비동기 UART 데이터 수집
- SD 카드 로깅
- 터치 인터페이스
- ADC 전압 모니터링
"""

import network
import time
import ntptime
from machine import Pin, SPI, SoftSPI, UART, ADC, RTC, reset
import ustruct
import os
import uasyncio as asyncio
from async_queue import Queue
import gc

# 필요한 라이브러리 임포트
from ili9341 import Display
from xpt2046 import Touch 
import freesans20

try:
    from sdcard import SDCard
except ImportError:
    print("Warning: sdcard.py library not found.")
    SDCard = None

# === 설정 및 상수 ===
class Config:
    # WiFi 설정
    WIFI_SSID = "wavesim"
    WIFI_PASSWORD = "41488628"
    WIFI_TIMEOUT = 15
    
    # 디스플레이 색상
    BLACK = 0x0000
    WHITE = 0xFFFF
    GREEN = 0x07E0
    CYAN = 0x07FF
    RED = 0xF800
    BLUE = 0x001F
    ORANGE = 0xFD20
    
    # 터치 보정 파라미터
    X_OFFSET = 0
    Y_OFFSET = 0
    X_SCALE = 1.0
    Y_SCALE = 1.0
    
    # ADC 전압 측정 설정
    ADC_VREF = 3.3              # ADC 기준 전압 (V)
    ADC_MAX_RAW = 4095          # 12bit ADC 최대값
    VOLTAGE_DIVIDER_RATIO = 0.109  # 저항분압비 (R2/(R1+R2))
    VOLTAGE_CALIBRATION = 1.0   # 보정 계수 (실측값에 따라 조정)
    VOLTAGE_OFFSET = 0.0        # 오프셋 보정 (V)
    
    # 기본값
    DEFAULT_BAUDRATE = 9600
    QUEUE_MAX_SIZE = 100
    DISPLAY_UPDATE_INTERVAL = 1000  # ms
    UART_READ_INTERVAL = 20  # ms
    SD_WRITE_INTERVAL = 50  # ms (100에서 50으로 단축 - 더 빠른 처리)
    SD_BURST_WRITE_COUNT = 5  # SD 재연결 시 한 번에 처리할 데이터 개수
    SD_RECONNECT_CHECK_INTERVAL = 3  # SD 재연결 체크 간격(초)

# === 전역 변수 ===
class SystemState:
    def __init__(self):
        self.rtc = RTC()
        self.uart2 = None
        self.adc = None
        self.selected_baudrate = Config.DEFAULT_BAUDRATE
        self.sd_available = False
        self.voltage = 0.0
        self.adc_raw = 0  # ADC raw 값 추가
        self.data_queue = Queue()
        self.display = None
        self.touch = None
        self.font_height = freesans20.height()
        self.system_running = True
        self.last_touch_time = 0
        
    def reset_system(self):
        """시스템 리셋"""
        print("System reset requested...")
        time.sleep(1)
        reset()

# 전역 시스템 상태
state = SystemState()

# === 디스플레이 및 터치 초기화 ===
def init_display():
    """디스플레이 초기화"""
    try:
        spi_display = SPI(1, baudrate=40000000, sck=Pin(14), mosi=Pin(13), miso=Pin(12))
        display = Display(spi_display, cs=Pin(15), dc=Pin(2), rst=Pin(4), 
                         width=320, height=240, rotation=0, bgr=True)
        Pin(21, Pin.OUT).value(1)  # 백라이트
        display.clear(Config.BLACK)
        state.display = display
        print("Display initialized successfully")
        return True
    except Exception as e:
        print(f"Display initialization failed: {e}")
        return False

def init_touch():
    """터치 패널 초기화 및 보정"""
    try:
        spi_touch = SoftSPI(baudrate=100000, sck=Pin(25), mosi=Pin(32), miso=Pin(39))
        pen_irq = Pin(36, Pin.IN, Pin.PULL_UP)
        
        # 보정 데이터 로드
        try:
            with open('cal.raw', 'r') as f:
                data = [int(val) for val in f.readline().split(',')]
            
            x_min_raw, x_max_raw, y_min_raw, y_max_raw = data
            print(f"Calibration data loaded: X({x_min_raw}~{x_max_raw}), Y({y_min_raw}~{y_max_raw})")
            
            # 터치 보정 적용
            x_range = (x_max_raw - x_min_raw) * Config.X_SCALE
            x_center = (x_min_raw + x_max_raw) / 2
            x_min_tuned = x_center - x_range / 2 + Config.X_OFFSET
            x_max_tuned = x_center + x_range / 2 + Config.X_OFFSET

            y_range = (y_max_raw - y_min_raw) * Config.Y_SCALE
            y_center = (y_min_raw + y_max_raw) / 2
            y_min_tuned = y_center - y_range / 2 + Config.Y_OFFSET
            y_max_tuned = y_center + y_range / 2 + Config.Y_OFFSET
            
            # 터치 초기화 (320x240 화면에 맞게)
            touch = Touch(spi_touch, cs=Pin(33), int_pin=pen_irq, 
                         width=320, height=240,
                         x_min=x_min_tuned, x_max=x_max_tuned,
                         y_min=y_min_tuned, y_max=y_max_tuned)
            
            state.touch = touch
            print("Touch initialized with calibration data")
            print(f"Touch ranges - X: {x_min_tuned:.0f}~{x_max_tuned:.0f}, Y: {y_min_tuned:.0f}~{y_max_tuned:.0f}")
            return True
            
        except (OSError, ValueError) as e:
            print(f"Touch calibration failed: {e}")
            print("Using optimized default touch settings...")
            
            # 디버그 결과를 바탕으로 한 최적화된 기본 설정
            # 실제 테스트 결과: X(1~195), Y(66~193) 범위 확인됨
            touch = Touch(spi_touch, cs=Pin(33), int_pin=pen_irq, 
                         width=320, height=240,
                         x_min=100, x_max=4000,    # 넓은 범위로 설정
                         y_min=300, y_max=3800)    # 넓은 범위로 설정
            state.touch = touch
            print("Touch initialized with optimized default settings")
            return True
            
    except Exception as e:
        print(f"Touch initialization failed: {e}")
        return False

# === 텍스트 렌더링 함수 ===
def draw_multiline_text(text, x, y, font, color, background):
    """멀티라인 텍스트 그리기 (최적화됨)"""
    if not state.display:
        return
        
    current_x, current_y = x, y
    color_bytes = ustruct.pack('>H', color)
    background_bytes = ustruct.pack('>H', background)
    
    for char in text:
        if char == '\n':
            current_y += state.font_height
            current_x = x
            continue
            
        if current_y + state.font_height > state.display.height:
            break
            
        try:
            bitmap, height, width = font.get_ch(char)
            
            if current_x + width > state.display.width:
                current_y += state.font_height
                current_x = x
                
            # 비트맵을 RGB565로 변환
            color_buf = bytearray(width * height * 2)
            for y_pos in range(height):
                for x_pos in range(width):
                    byte_index = (y_pos * ((width + 7) // 8)) + (x_pos // 8)
                    bit_index = 7 - (x_pos % 8)
                    
                    if byte_index < len(bitmap):
                        pixel_on = (bitmap[byte_index] >> bit_index) & 1
                        buffer_index = (y_pos * width + x_pos) * 2
                        
                        if pixel_on:
                            color_buf[buffer_index:buffer_index + 2] = color_bytes
                        else:
                            color_buf[buffer_index:buffer_index + 2] = background_bytes
            
            state.display.draw_sprite(color_buf, current_x, current_y, width, height)
            current_x += width
            
        except Exception as e:
            print(f"Character rendering error: {e}")
            current_x += 10  # 기본 폭으로 스킵

# === 로그 시스템 ===
class LogSystem:
    def __init__(self, max_lines=None):
        self.log_lines = []
        if max_lines is None:
            self.max_lines = (state.display.height // state.font_height) if state.display else 10
        else:
            self.max_lines = max_lines
    
    def log_to_screen(self, new_message, clear_screen=False):
        """화면에 로그 출력"""
        if clear_screen:
            self.log_lines = []
            if state.display:
                state.display.clear(Config.BLACK)
        
        new_lines = new_message.split('\n')
        for line in new_lines:
            self.log_lines.append(line)
            print(line)  # 시리얼 출력도 유지
        
        # 최대 라인 수 제한
        while len(self.log_lines) > self.max_lines:
            self.log_lines.pop(0)
        
        if state.display:
            self._refresh_display()
    
    def _refresh_display(self):
        """디스플레이 새로고침"""
        y_pos = 0
        for line in self.log_lines:
            if y_pos + state.font_height <= state.display.height:
                state.display.fill_rectangle(0, y_pos, state.display.width, 
                                           state.font_height, Config.BLACK)
                draw_multiline_text(line, 10, y_pos, freesans20, Config.WHITE, Config.BLACK)
                y_pos += state.font_height

logger = LogSystem()

# === SD 카드 관리 ===
class SDCardManager:
    def __init__(self):
        self.sd = None
        self.mounted = False
    
    def check_and_mount(self):
        """SD 카드 확인 및 마운트"""
        if SDCard is None:
            return False
            
        try:
            if self.mounted:
                try:
                    os.listdir('/sd')
                    return True
                except:
                    self.mounted = False
            
            spi_sd = SPI(2, baudrate=1000000, sck=Pin(18), mosi=Pin(23), miso=Pin(19))
            self.sd = SDCard(spi_sd, Pin(5))
            os.mount(self.sd, '/sd')
            os.listdir('/sd')  # 테스트
            
            # CSV 헤더 생성
            self._ensure_log_file()
            self.mounted = True
            state.sd_available = True
            return True
            
        except Exception as e:
            print(f"SD card error: {e}")
            self._cleanup()
            return False
    
    def _ensure_log_file(self):
        """로그 파일 존재 확인 및 생성"""
        try:
            dt = state.rtc.datetime()
            log_filename = f"/sd/{dt[0]}-{dt[1]:02d}-{dt[2]:02d}.csv"
            try:
                os.stat(log_filename)
            except OSError:
                with open(log_filename, 'w') as f:
                    f.write("Timestamp,Baudrate,Voltage,ADC_Raw,Data\n")
                    
        except Exception as e:
            print(f"Log file creation error: {e}")
    
    def write_log(self, log_line):
        """SD 카드에 로그 쓰기 (배치 처리 지원)"""
        if not self.mounted:
            return False
            
        try:
            dt = state.rtc.datetime()
            log_filename = f"/sd/{dt[0]}-{dt[1]:02d}-{dt[2]:02d}.csv"
            
            # 파일을 append 모드로 열어서 한 번에 쓰기 (더 효율적)
            with open(log_filename, 'a') as f:
                f.write(log_line)
                f.flush()  # 즉시 디스크에 쓰기
            return True
            
        except Exception as e:
            print(f"SD write error: {e}")
            self._cleanup()
            return False
    
    def _cleanup(self):
        """SD 카드 정리"""
        self.mounted = False
        state.sd_available = False
        try:
            os.umount('/sd')
        except:
            pass

sd_manager = SDCardManager()

# === WiFi 및 시간 동기화 ===
def sync_time_with_wifi():
    """WiFi 연결 및 시간 동기화"""
    logger.log_to_screen(f"Connecting to:\n{Config.WIFI_SSID}", clear_screen=True)
    
    wlan = network.WLAN(network.STA_IF)
    wlan.active(False)
    time.sleep_ms(500)
    wlan.active(True)
    wlan.connect(Config.WIFI_SSID, Config.WIFI_PASSWORD)
    
    timeout = Config.WIFI_TIMEOUT
    while timeout > 0:
        if wlan.isconnected():
            break
        timeout -= 1
        
        if state.display:
            state.display.fill_rectangle(0, state.font_height * 2, 
                                       state.display.width, state.font_height, Config.BLACK)
            draw_multiline_text(f" . . . {timeout}s left", 10, state.font_height * 2, 
                              freesans20, Config.WHITE, Config.BLACK)
        time.sleep(1)
    
    if wlan.isconnected():
        logger.log_to_screen(f"WiFi Connected!\nIP: {wlan.ifconfig()[0]}")
        logger.log_to_screen("Syncing time (NTP)...")
        
        try:
            ntptime.host = 'time.bora.net'
            KST_OFFSET = 9 * 3600
            timestamp = ntptime.get_ntp_time() + KST_OFFSET
            lt = time.localtime(timestamp)
            state.rtc.datetime((lt[0], lt[1], lt[2], lt[6], lt[3], lt[4], lt[5], 0))
            logger.log_to_screen("Time sync success!")
            time.sleep(1)
        except Exception as e:
            logger.log_to_screen(f"NTP sync failed:\n {e}")
            time.sleep(2)
        finally:
            wlan.active(False)
    else:
        logger.log_to_screen("WiFi connection\nfailed.")
        time.sleep(2)

# === ADC 보정 함수 ===
def calibrate_adc():
    """ADC 전압 측정 보정"""
    if not state.adc:
        print("ADC not initialized")
        return False
    
    print("\n=== ADC Voltage Calibration ===")
    print("1. 알려진 전압(예: 12V, 24V)을 ADC 입력에 연결하세요")
    print("2. 실제 전압값을 입력하면 보정계수가 계산됩니다")
    
    try:
        # 현재 ADC 값 읽기
        raw_value = state.adc.read()
        adc_voltage = (raw_value / Config.ADC_MAX_RAW) * Config.ADC_VREF
        calculated_voltage = adc_voltage / Config.VOLTAGE_DIVIDER_RATIO
        
        print(f"ADC Raw: {raw_value}")
        print(f"ADC Voltage: {adc_voltage:.3f}V")
        print(f"Calculated Input: {calculated_voltage:.2f}V")
        print(f"Current Calibration: {Config.VOLTAGE_CALIBRATION:.3f}")
        
        # 실제 전압 입력 (시리얼 입력 시뮬레이션)
        # 실제 사용시에는 터치스크린이나 시리얼 인터페이스로 입력받을 수 있음
        actual_voltage = float(input("실제 전압값 입력 (V): "))
        
        if calculated_voltage > 0:
            new_calibration = actual_voltage / calculated_voltage
            print(f"새로운 보정계수: {new_calibration:.3f}")
            
            # 보정계수 적용 확인
            apply = input("보정계수를 적용하시겠습니까? (y/n): ")
            if apply.lower() == 'y':
                Config.VOLTAGE_CALIBRATION = new_calibration
                print("보정계수가 적용되었습니다.")
                return True
        
        return False
        
    except Exception as e:
        print(f"Calibration error: {e}")
        return False

def get_voltage_reading():
    """현재 전압 읽기 (보정 적용)"""
    if not state.adc:
        return 0.0, 0
    
    try:
        raw_value = state.adc.read()
        adc_voltage = (raw_value / Config.ADC_MAX_RAW) * Config.ADC_VREF
        actual_voltage = (adc_voltage / Config.VOLTAGE_DIVIDER_RATIO) * Config.VOLTAGE_CALIBRATION + Config.VOLTAGE_OFFSET
        return actual_voltage, raw_value
    except:
        return 0.0, 0
def wait_for_pen_release():
    """펜 릴리즈 대기 (디바운싱)"""
    time.sleep_ms(50)
    if state.touch and state.touch.int_pin:
        while state.touch.int_pin.value() == 0:
            time.sleep_ms(20)
    time.sleep_ms(50)

def is_touch_in_rect(touch_coords, rect):
    """터치가 사각형 내부에 있는지 확인 - 터치 좌표 변환 적용"""
    if not touch_coords:
        return False
    
    # raw 터치 좌표
    raw_x, raw_y = touch_coords[0], touch_coords[1]
    
    # 터치 좌표를 화면 좌표로 변환
    # 115200 버튼 오른쪽 하단: 터치(162, 147) → 화면(210, 110)
    # 4800 버튼 왼쪽 상단 추정: 터치(1, 66) → 화면(10, 50)
    
    # 선형 변환 적용
    # X: 터치 범위 1~162를 화면 범위 10~210으로 변환
    # Y: 터치 범위 66~147를 화면 범위 50~110으로 변환
    
    touch_x_min, touch_x_max = 1, 162
    touch_y_min, touch_y_max = 66, 147
    screen_x_min, screen_x_max = 10, 210
    screen_y_min, screen_y_max = 50, 110
    
    # 선형 보간으로 좌표 변환
    screen_x = int((raw_x - touch_x_min) * (screen_x_max - screen_x_min) / (touch_x_max - touch_x_min) + screen_x_min)
    screen_y = int((raw_y - touch_y_min) * (screen_y_max - screen_y_min) / (touch_y_max - touch_y_min) + screen_y_min)
    
    # 화면 경계 내로 제한
    screen_x = max(0, min(319, screen_x))
    screen_y = max(0, min(239, screen_y))
    
    rect_x, rect_y, rect_w, rect_h = rect
    
    # 디버깅용 출력
    print(f"Touch: raw=({raw_x}, {raw_y}) -> screen=({screen_x}, {screen_y}), rect=({rect_x}, {rect_y}, {rect_w}, {rect_h})")
    
    # 변환된 화면 좌표로 버튼 영역 확인
    is_inside = (rect_x <= screen_x <= (rect_x + rect_w) and 
                 rect_y <= screen_y <= (rect_y + rect_h))
    
    if is_inside:
        print(f"✓ Touch INSIDE button area!")
    else:
        print(f"✗ Touch outside button area")
    
    return is_inside

# === Baudrate 선택 화면 ===
def select_baudrate_screen():
    """Baudrate 선택 터치 인터페이스 - 6개 옵션 3x2 배치"""
    if not state.touch:
        logger.log_to_screen("Touch not ready.")
        time.sleep(3)
        return Config.DEFAULT_BAUDRATE
    
    STATE_SELECT = 1
    STATE_CONFIRM = 2
    current_state = STATE_SELECT
    selected_baud = None
    
    font = freesans20
    
    # 6개 Baudrate 옵션을 3x2 배치로 구성
    # 화면 크기: 320x240에 맞게 최적화 (원래 크기로 복원)
    button_width = 85
    button_height = 40
    margin_x = 10
    margin_y = 50
    spacing_x = 15
    spacing_y = 20
    
    # 전체 너비 계산: 10 + 85 + 15 + 85 + 15 + 85 + 10 = 305 (320 이내)
    baud_options = [
        # 첫 번째 줄 (상단)
        {'val': 4800, 'rect': (margin_x, margin_y, button_width, button_height)},
        {'val': 9600, 'rect': (margin_x + button_width + spacing_x, margin_y, button_width, button_height)},
        {'val': 19200, 'rect': (margin_x + 2 * (button_width + spacing_x), margin_y, button_width, button_height)},
        
        # 두 번째 줄 (하단)
        {'val': 38400, 'rect': (margin_x, margin_y + button_height + spacing_y, button_width, button_height)},
        {'val': 57600, 'rect': (margin_x + button_width + spacing_x, margin_y + button_height + spacing_y, button_width, button_height)},
        {'val': 115200, 'rect': (margin_x + 2 * (button_width + spacing_x), margin_y + button_height + spacing_y, button_width, button_height)}
    ]
    
    # 확인 버튼들 (화면 하단 원래 위치로 복원)
    confirm_buttons = {
        'ok': {'text': 'OK', 'rect': (60, 170, 80, 40), 'color': Config.GREEN},
        'cancel': {'text': 'Cancel', 'rect': (180, 170, 80, 40), 'color': Config.RED}
    }
    
    def draw_button(rect, color, text, text_color=Config.WHITE):
        """버튼 그리기 - 개선된 버전"""
        r_x, r_y, r_w, r_h = rect
        
        # 버튼 배경 채우기
        state.display.fill_rectangle(r_x, r_y, r_w, r_h, color)
        
        # 테두리 그리기
        state.display.fill_rectangle(r_x, r_y, r_w, 2, Config.WHITE)  # 상단
        state.display.fill_rectangle(r_x, r_y + r_h - 2, r_w, 2, Config.WHITE)  # 하단
        state.display.fill_rectangle(r_x, r_y, 2, r_h, Config.WHITE)  # 좌측
        state.display.fill_rectangle(r_x + r_w - 2, r_y, 2, r_h, Config.WHITE)  # 우측
        
        # 텍스트 중앙 정렬을 위한 계산
        text_width = sum(font.get_ch(c)[2] for c in text if c != '\n')
        text_x = r_x + (r_w - text_width) // 2
        text_y = r_y + (r_h - state.font_height) // 2
        
        # 텍스트가 버튼 영역을 벗어나지 않도록 보정
        if text_x < r_x + 2:
            text_x = r_x + 2
        if text_x + text_width > r_x + r_w - 2:
            text_x = r_x + r_w - text_width - 2
            
        draw_multiline_text(text, text_x, text_y, font, text_color, color)
    
    def draw_select_screen():
        """선택 화면 그리기"""
        state.display.clear(Config.BLACK)
        
        # 타이틀
        title_text = "Select UART Baud Rate"
        title_width = sum(font.get_ch(c)[2] for c in title_text)
        title_x = (state.display.width - title_width) // 2
        draw_multiline_text(title_text, title_x, 10, font, Config.WHITE, Config.BLACK)
        
        # Baudrate 버튼들 그리기
        for option in baud_options:
            baud_text = str(option['val'])
            draw_button(option['rect'], Config.BLUE, baud_text)
    
    def draw_confirm_screen(baudrate):
        """확인 화면 그리기"""
        state.display.clear(Config.BLACK)
        
        # 확인 메시지
        confirm_text = f"Set baudrate to\n{baudrate}?"
        confirm_x = (state.display.width - 180) // 2  # 대략적인 텍스트 폭 추정
        draw_multiline_text(confirm_text, confirm_x, 60, font, Config.WHITE, Config.BLACK)
        
        # 확인/취소 버튼
        for btn in confirm_buttons.values():
            draw_button(btn['rect'], btn['color'], btn['text'])
    
    # 초기 화면 그리기
    draw_select_screen()
    
    while True:
        try:
            if state.touch.int_pin and state.touch.int_pin.value() == 0:  # 터치 감지
                coords = state.touch.get_touch()
                wait_for_pen_release()
                
                if coords:
                    if current_state == STATE_SELECT:
                        # Baudrate 옵션 확인
                        for option in baud_options:
                            if is_touch_in_rect(coords, option['rect']):
                                selected_baud = option['val']
                                current_state = STATE_CONFIRM
                                draw_confirm_screen(selected_baud)
                                break
                    
                    elif current_state == STATE_CONFIRM:
                        # OK/Cancel 버튼 확인
                        if is_touch_in_rect(coords, confirm_buttons['ok']['rect']):
                            return selected_baud
                        
                        elif is_touch_in_rect(coords, confirm_buttons['cancel']['rect']):
                            current_state = STATE_SELECT
                            selected_baud = None
                            draw_select_screen()
            
            time.sleep_ms(50)
            
        except Exception as e:
            print(f"Touch handling error: {e}")
            time.sleep_ms(100)

# === 비동기 작업들 ===
async def uart_reader():
    """UART 데이터 읽기 태스크"""
    receive_buffer = bytearray()
    print("UART reader task started.")
    
    while state.system_running:
        try:
            if state.uart2 and state.uart2.any():
                new_data = state.uart2.read()
                if new_data:
                    receive_buffer.extend(new_data)
                    
                    # 완전한 라인 처리
                    while b'\r\n' in receive_buffer:
                        end_index = receive_buffer.find(b'\r\n')
                        packet_bytes = receive_buffer[:end_index]
                        receive_buffer = receive_buffer[end_index + 2:]
                        
                        try:
                            uart_text = packet_bytes.decode('utf-8').strip()
                            if uart_text:  # 빈 문자열 무시
                                # ✅ 데이터 수신 시점의 시간을 기록 (초 단위)
                                receive_time = state.rtc.datetime()
                                await state.data_queue.put((receive_time, state.voltage, state.adc_raw, uart_text))
                                
                                # 화면에 최신 데이터 표시
                                if state.display:
                                    state.display.fill_rectangle(10, state.font_height * 2, 300, 
                                                                state.display.height - (state.font_height * 3), Config.BLACK)
                                    draw_multiline_text(uart_text, 10, state.font_height * 2, 
                                                      freesans20, Config.WHITE, Config.BLACK)
                        
                        except UnicodeDecodeError as e:
                            print(f"UART decode error: {e}")
                        
                        # 큐 크기 제한 및 경고
                        if state.data_queue.qsize() > Config.QUEUE_MAX_SIZE:
                            try:
                                await state.data_queue.get()  # 오래된 데이터 제거
                                print(f"Queue overflow - removed oldest data. Current size: {state.data_queue.qsize()}")
                            except:
                                pass
            
            await asyncio.sleep_ms(Config.UART_READ_INTERVAL)
            
        except Exception as e:
            print(f"UART reader error: {e}")
            await asyncio.sleep_ms(500)

async def sd_writer():
    """SD 카드 쓰기 태스크 (개선된 버전)"""
    print("SD writer task started.")
    last_queue_update = 0
    
    while state.system_running:
        try:
            if state.sd_available and not state.data_queue.empty():
                # SD 카드가 재연결되었을 때 버스트 모드로 빠르게 처리
                processed_count = 0
                burst_limit = Config.SD_BURST_WRITE_COUNT
                
                # 큐에 많은 데이터가 쌓여있으면 더 많이 처리
                queue_size = state.data_queue.qsize()
                if queue_size > 20:
                    burst_limit = min(10, queue_size // 2)  # 최대 10개까지, 또는 큐의 절반
                elif queue_size > 50:
                    burst_limit = min(20, queue_size // 3)  # 큐가 많이 쌓이면 더 적극적으로
                
                # 버스트 처리
                while processed_count < burst_limit and not state.data_queue.empty():
                    try:
                        log_item = await state.data_queue.get()
                        receive_time, log_voltage, adc_raw, log_data = log_item  # ADC raw 값 추가
                        
                        # ✅ 수신 시점의 시간으로 로그 포맷 생성 (초 단위까지)
                        dt_str_log = f"{receive_time[0]}-{receive_time[1]:02d}-{receive_time[2]:02d} {receive_time[4]:02d}:{receive_time[5]:02d}:{receive_time[6]:02d}"
                        log_line = f"{dt_str_log},{state.selected_baudrate},{log_voltage:.2f},{adc_raw},{log_data}\n"
                        
                        # SD 카드에 쓰기
                        if sd_manager.write_log(log_line):
                            processed_count += 1
                        else:
                            # 쓰기 실패 시 큐에 다시 넣고 중단
                            await state.data_queue.put(log_item)
                            break
                    except Exception as e:
                        print(f"Burst write error: {e}")
                        break
                
                # 화면 업데이트 (너무 자주 업데이트하지 않도록 제한)
                current_time = time.ticks_ms()
                if time.ticks_diff(current_time, last_queue_update) > 200:  # 200ms마다만 업데이트
                    if state.display:
                        remaining_queue = state.data_queue.qsize()
                        state.display.fill_rectangle(10, state.display.height - state.font_height, 
                                                    250, state.font_height, Config.BLACK)
                        
                        if processed_count > 0:
                            if remaining_queue > 0:
                                draw_multiline_text(f"Saving... ({remaining_queue})", 
                                                  10, state.display.height - state.font_height, 
                                                  freesans20, Config.CYAN, Config.BLACK)
                            else:
                                draw_multiline_text(f"Logged ({remaining_queue})", 
                                                  10, state.display.height - state.font_height, 
                                                  freesans20, Config.GREEN, Config.BLACK)
                    last_queue_update = current_time
                
                # 처리된 데이터가 있으면 짧게 대기, 없으면 정상 대기
                if processed_count > 0:
                    await asyncio.sleep_ms(10)  # 빠른 처리를 위해 짧은 대기
                else:
                    await asyncio.sleep_ms(Config.SD_WRITE_INTERVAL)
                    
            else:
                # SD 카드가 없거나 큐가 비어있을 때
                if not state.sd_available and not state.data_queue.empty():
                    current_time = time.ticks_ms()
                    if time.ticks_diff(current_time, last_queue_update) > 500:  # 500ms마다 업데이트
                        if state.display:
                            queue_count = state.data_queue.qsize()
                            state.display.fill_rectangle(10, state.display.height - state.font_height, 
                                                        250, state.font_height, Config.BLACK)
                            draw_multiline_text(f"No SD ({queue_count})", 
                                              10, state.display.height - state.font_height, 
                                              freesans20, Config.ORANGE, Config.BLACK)
                        last_queue_update = current_time
                
                await asyncio.sleep_ms(Config.SD_WRITE_INTERVAL)
            
        except Exception as e:
            print(f"SD writer error: {e}")
            await asyncio.sleep_ms(500)

async def display_updater():
    """디스플레이 업데이트 태스크"""
    print("Display updater task started.")
    
    while state.system_running:
        try:
            if state.display:
                current_time = state.rtc.datetime()
                datetime_str = f"{current_time[0]}-{current_time[1]:02d}-{current_time[2]:02d} {current_time[4]:02d}:{current_time[5]:02d}:{current_time[6]:02d}"
                
                # 상태 정보 업데이트
                sd_text = "SD:OK" if state.sd_available else "SD:--"
                baud_text = f"B:{state.selected_baudrate}"
                
                # 상단 정보 영역 클리어
                state.display.fill_rectangle(0, 0, state.display.width, state.font_height * 2, Config.BLACK)
                
                # 시간 표시
                draw_multiline_text(datetime_str, 10, 0, freesans20, Config.CYAN, Config.BLACK)
                
                # SD 상태 표시 (우측 상단)
                sd_text_width = sum(freesans20.get_ch(c)[2] for c in sd_text)
                sd_color = Config.GREEN if state.sd_available else Config.ORANGE
                draw_multiline_text(sd_text, state.display.width - sd_text_width - 10, 0, 
                                  freesans20, sd_color, Config.BLACK)
                
                # ADC 전압 표시 (30V 범위 지원)
                if state.adc:
                    try:
                        raw_value = state.adc.read()
                        state.adc_raw = raw_value  # raw 값 저장
                        
                        # 30V 범위 전압 계산
                        adc_voltage = (raw_value / Config.ADC_MAX_RAW) * Config.ADC_VREF
                        actual_voltage = (adc_voltage / Config.VOLTAGE_DIVIDER_RATIO) * Config.VOLTAGE_CALIBRATION + Config.VOLTAGE_OFFSET
                        state.voltage = actual_voltage
                        
                        # 전압 표시 (소수점 2자리)
                        adc_text = f"V: {state.voltage:.2f}V ({state.adc_raw})"
                        draw_multiline_text(adc_text, 10, state.font_height, freesans20, Config.GREEN, Config.BLACK)
                    except Exception as e:
                        print(f"ADC read error: {e}")
                
                # Baudrate 표시 (우측 두 번째 줄)
                baud_text_width = sum(freesans20.get_ch(c)[2] for c in baud_text)
                draw_multiline_text(baud_text, state.display.width - baud_text_width - 10, state.font_height, 
                                  freesans20, Config.WHITE, Config.BLACK)
            
            await asyncio.sleep_ms(Config.DISPLAY_UPDATE_INTERVAL)
            
        except Exception as e:
            print(f"Display updater error: {e}")
            await asyncio.sleep_ms(1000)

async def system_monitor():
    """시스템 모니터링 태스크 (개선된 SD 재연결)"""
    print("System monitor task started.")
    
    while state.system_running:
        try:
            # 메모리 사용량 확인
            free_mem = gc.mem_free()
            if free_mem < 10000:  # 10KB 미만
                print(f"Low memory warning: {free_mem} bytes free")
                gc.collect()
            
            # SD 카드 재연결 시도 (더 자주 체크)
            if not state.sd_available:
                print("Attempting to reconnect SD card...")
                if sd_manager.check_and_mount():
                    queue_size = state.data_queue.qsize()
                    print(f"SD card reconnected! {queue_size} items in queue ready to save")
                    
                    # SD 재연결 시 즉시 화면 업데이트
                    if state.display:
                        state.display.fill_rectangle(10, state.display.height - state.font_height, 
                                                    250, state.font_height, Config.BLACK)
                        draw_multiline_text(f"SD Ready! ({queue_size})", 
                                          10, state.display.height - state.font_height, 
                                          freesans20, Config.GREEN, Config.BLACK)
            
            # SD 카드가 있을 때는 덜 자주 체크
            if state.sd_available:
                await asyncio.sleep(10)  # 10초마다 체크
            else:
                await asyncio.sleep(Config.SD_RECONNECT_CHECK_INTERVAL)  # 3초마다 체크
            
        except Exception as e:
            print(f"System monitor error: {e}")
            await asyncio.sleep(5)

# === 메인 함수 ===
async def main():
    """메인 비동기 함수"""
    print("=== ESP32 Data Logger Starting ===")
    
    try:
        # 하드웨어 초기화
        if not init_display():
            print("Display initialization failed - continuing without display")
        
        if not init_touch():
            print("Touch initialization failed - using default settings")
        
        # 시스템 초기화
        if state.touch:
            sync_time_with_wifi()
            
            logger.log_to_screen("Checking SD card...", clear_screen=True)
            sd_manager.check_and_mount()
            
            if state.sd_available:
                logger.log_to_screen("SD Card: Ready\nData will be saved")
            else:
                logger.log_to_screen("SD Card: Not found\nDisplay only mode")
            time.sleep(2)
            
            # Baudrate 선택
            state.selected_baudrate = select_baudrate_screen()
            logger.log_to_screen(f"UART Baud Rate set to:\n{state.selected_baudrate}", clear_screen=True)
            time.sleep(2)
        
        # UART 및 ADC 초기화
        state.uart2 = UART(2, baudrate=state.selected_baudrate, tx=Pin(22), rx=Pin(27))
        state.adc = ADC(Pin(35))
        state.adc.atten(ADC.ATTN_11DB)
        
        if state.display:
            state.display.clear(Config.BLACK)
        
        print(f"UART initialized at {state.selected_baudrate} baud")
        print("Starting async tasks...")
        
        # 비동기 태스크 시작
        tasks = [
            asyncio.create_task(uart_reader()),
            asyncio.create_task(sd_writer()),
            asyncio.create_task(display_updater()),
            asyncio.create_task(system_monitor())
        ]
        
        print("All tasks started - system running")
        
        # 메인 루프
        while state.system_running:
            await asyncio.sleep(5)
            
            # 시스템 건강 상태 체크
            queue_size = state.data_queue.qsize()
            if queue_size > Config.QUEUE_MAX_SIZE * 0.8:
                print(f"Queue size warning: {queue_size}/{Config.QUEUE_MAX_SIZE}")
                
            # SD 카드 없이 데이터가 계속 쌓이는 경우 알림
            if not state.sd_available and queue_size > 10:
                print(f"SD card missing - {queue_size} items queued")
        
        # 종료 처리
        print("Shutting down tasks...")
        for task in tasks:
            task.cancel()
        
    except KeyboardInterrupt:
        print("Program interrupted by user")
    except Exception as e:
        print(f"Critical error in main: {e}")
        if state.display:
            logger.log_to_screen(f"System Error:\n{str(e)[:30]}")
            time.sleep(5)
    finally:
        state.system_running = False
        print("System cleanup completed")

# === 프로그램 실행 ===
if __name__ == "__main__":
    try:
        print("Starting ESP32 Data Logger...")
        asyncio.run(main())
    except Exception as e:
        print(f"Fatal error: {e}")
        time.sleep(2)
        state.reset_system()
    finally:
        asyncio.new_event_loop()