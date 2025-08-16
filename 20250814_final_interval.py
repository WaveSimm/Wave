# logger_sensor_touch_async_final_fixed.py
"""
ESP32 기반 터치스크린 데이터 로거 (최종 수정 버전)
- Aanderaa 센서 인터벌 변경 기능 추가
- SD카드 쓰기 실패 및 재연결 로직 개선, 비동기 작업 안정성 강화
"""

import network
import time
import ntptime
from machine import Pin, SPI, SoftSPI, UART, ADC, RTC, reset
import ustruct
import os
import uasyncio as asyncio
import gc

# --- 사용자 제공 라이브러리 임포트 ---
from ili9341 import Display
from xpt2046 import Touch 
import freesans20
from async_queue import Queue as AsyncQueue

try:
    from sdcard import SDCard
except ImportError:
    print("Warning: sdcard.py library not found.")
    SDCard = None

# === 설정 및 상수 ===
class Config:
    WIFI_SSID = "wavesim"
    WIFI_PASSWORD = "41488628"
    WIFI_TIMEOUT = 10
    
    BLACK = 0x0000; WHITE = 0xFFFF; GREEN = 0x07E0; CYAN = 0x07FF
    RED = 0xF800; BLUE = 0x001F; ORANGE = 0xFD20; YELLOW = 0xFFE0
    
    ADC_VREF = 3.3; ADC_MAX_RAW = 4095; VOLTAGE_DIVIDER_RATIO = 0.109
    
    DEFAULT_BAUDRATE = 9600
    QUEUE_MAX_SIZE = 200
    DISPLAY_UPDATE_INTERVAL = 1000
    UART_READ_INTERVAL = 20
    SD_WRITE_INTERVAL = 100
    SD_BATCH_SIZE = 10

# === 전역 변수 ===
class SystemState:
    def __init__(self):
        self.rtc = RTC()
        self.uart2 = None
        self.adc = None
        self.selected_baudrate = Config.DEFAULT_BAUDRATE
        self.sd_available = False
        self.voltage = 0.0
        self.adc_raw = 0
        self.data_queue = AsyncQueue(maxsize=Config.QUEUE_MAX_SIZE)
        self.display = None
        self.touch = None
        self.font_height = freesans20.height()
        self.system_running = True
        self.latest_uart_message = ""

    def reset_system(self):
        print("System reset requested..."); time.sleep(1); reset()

state = SystemState()

# === 디스플레이 및 터치 초기화 ===
def init_display():
    try:
        spi_display = SPI(1, baudrate=40000000, sck=Pin(14), mosi=Pin(13), miso=Pin(12))
        display = Display(spi_display, cs=Pin(15), dc=Pin(2), rst=Pin(4), 
                         width=320, height=240, rotation=0, bgr=True)
        Pin(21, Pin.OUT).value(1)
        display.clear(Config.BLACK)
        state.display = display
        print("Display initialized successfully")
        return True
    except Exception as e:
        print(f"Display initialization failed: {e}")
        return False

def init_touch():
    try:
        spi_touch = SoftSPI(baudrate=100000, sck=Pin(25), mosi=Pin(32), miso=Pin(39))
        pen_irq = Pin(36, Pin.IN, Pin.PULL_UP)
        cal_data = None
        try:
            with open('cal_raw.py', 'r') as f:
                cal_data = [int(val.strip()) for val in f.readline().split(',')]
            touch = Touch(spi_touch, cs=Pin(33), int_pin=pen_irq, 
                         width=320, height=240,
                         x_min=cal_data[0], x_max=cal_data[1],
                         y_min=cal_data[2], y_max=cal_data[3])
            print("Touch calibration loaded.")
        except (OSError, ValueError, IndexError):
            print("Touch calibration file not found or invalid. Using default.")
            touch = Touch(spi_touch, cs=Pin(33), int_pin=pen_irq, 
                         width=320, height=240,
                         x_min=0, x_max=4095, y_min=0, y_max=4095)
        
        state.touch = touch
        print("Touch initialized successfully.")
        return True
    except Exception as e:
        print(f"Touch initialization failed: {e}")
        state.touch = None
        return False

# === 텍스트 렌더링 함수 ===
def draw_text(text, x, y, font, color, background):
    if not state.display or not text: return
    current_x = x
    color_bytes = ustruct.pack('>H', color)
    background_bytes = ustruct.pack('>H', background)
    for char in str(text):
        try:
            bitmap, height, width = font.get_ch(char)
            if current_x + width > state.display.width:
                y += state.font_height; current_x = x
            buf = bytearray(width * height * 2)
            bytes_per_row = (width + 7) // 8
            for y_pos in range(height):
                for x_pos in range(width):
                    byte_index = (y_pos * bytes_per_row) + (x_pos // 8)
                    bit_index = 7 - (x_pos % 8)
                    buf_index = (y_pos * width + x_pos) * 2
                    if (bitmap[byte_index] >> bit_index) & 1:
                        buf[buf_index:buf_index + 2] = color_bytes
                    else:
                        buf[buf_index:buf_index + 2] = background_bytes
            state.display.draw_sprite(buf, current_x, y, width, height)
            current_x += width
        except Exception: current_x += 10

# === 로그 시스템 ===
class LogSystem:
    def __init__(self):
        self.log_lines = []
        self.max_lines = (state.display.height // state.font_height) if state.display else 10
    
    def log(self, message, clear=False):
        if clear:
            self.log_lines = [];
            if state.display: state.display.clear(Config.BLACK)
        if message:
            self.log_lines.extend(str(message).split('\n')); print(message)
        while len(self.log_lines) > self.max_lines: self.log_lines.pop(0)
        if state.display:
            y = 0
            for line in self.log_lines:
                state.display.fill_rectangle(0, y, state.display.width, state.font_height, Config.BLACK)
                draw_text(line, 10, y, freesans20, Config.WHITE, Config.BLACK)
                y += state.font_height

logger = LogSystem()

# === SD 카드 관리 ===
class SDCardManager:
    def __init__(self):
        self.sd = None; self.mounted = False
    
    def check_and_mount(self):
        if SDCard is None: return False
        try:
            if self.mounted: os.listdir('/sd'); return True
            spi_sd = SPI(2, baudrate=1000000, sck=Pin(18), mosi=Pin(23), miso=Pin(19))
            self.sd = SDCard(spi_sd, Pin(5))
            os.mount(self.sd, '/sd'); self._ensure_log_file()
            self.mounted = True; state.sd_available = True
            print("SD card mounted successfully")
            return True
        except Exception as e:
            print(f"SD card error: {e}"); self._cleanup(); return False
    
    def _ensure_log_file(self):
        dt = state.rtc.datetime()
        log_filename = f"/sd/{dt[0]}-{dt[1]:02d}-{dt[2]:02d}.csv"
        try: os.stat(log_filename)
        except OSError:
            with open(log_filename, 'w') as f: f.write("Timestamp,Baudrate,Voltage,ADC_Raw,Data\n")
            print(f"Created new log file: {log_filename}")
    
    def write_log_batch(self, log_lines_string):
        if not self.mounted: return False
        try:
            dt = state.rtc.datetime()
            log_filename = f"/sd/{dt[0]}-{dt[1]:02d}-{dt[2]:02d}.csv"
            with open(log_filename, 'a') as f: f.write(log_lines_string)
            return True
        except Exception as e:
            print(f"SD write error: {e}"); self._cleanup(); return False
    
    def _cleanup(self):
        self.mounted = False; state.sd_available = False
        try: os.umount('/sd')
        except: pass

sd_manager = SDCardManager()

# === WiFi 및 시간 동기화 ===
def sync_time_with_wifi():
    logger.log(f"Connecting to:\n{Config.WIFI_SSID}", clear=True)
    wlan = network.WLAN(network.STA_IF); wlan.active(True)
    wlan.connect(Config.WIFI_SSID, Config.WIFI_PASSWORD)
    
    timeout = Config.WIFI_TIMEOUT
    while not wlan.isconnected() and timeout > 0:
        logger.log(f"Connecting... {timeout}s"); time.sleep(1); timeout -= 1
    
    if wlan.isconnected():
        logger.log(f"WiFi Connected!\nIP: {wlan.ifconfig()[0]}")
        try:
            ntptime.settime()
            tm = time.localtime(time.time() + (9 * 3600))
            state.rtc.datetime((tm[0], tm[1], tm[2], tm[6], tm[3], tm[4], tm[5], 0))
            logger.log("Time sync success!")
        except Exception as e: logger.log(f"NTP sync failed:\n {e}")
        finally: wlan.active(False)
    else:
        logger.log("WiFi connection failed.")
    time.sleep(2)

# === 유틸리티 함수 ===
def get_voltage_reading():
    if not state.adc: return 0.0, 0
    raw = state.adc.read()
    volt = (raw / Config.ADC_MAX_RAW) * Config.ADC_VREF / Config.VOLTAGE_DIVIDER_RATIO
    return volt, raw

def wait_for_pen_release():
    time.sleep_ms(50)
    if state.touch and hasattr(state.touch, 'int_pin') and state.touch.int_pin:
        while state.touch.int_pin.value() == 0: time.sleep_ms(20)
    time.sleep_ms(50)

def is_touch_in_rect(touch_coords, rect):
    if not touch_coords: return False
    x, y, w, h = rect
    touch_x, touch_y = touch_coords[1], touch_coords[0]
    return x <= touch_x < x + w and y <= touch_y < y + h

# === UI 화면 함수들 ===
def draw_button(rect, color, text):
    x, y, w, h = rect
    state.display.fill_rectangle(x, y, w, h, color)
    border = 2
    state.display.fill_rectangle(x, y, w, border, Config.WHITE)
    state.display.fill_rectangle(x, y + h - border, w, border, Config.WHITE)
    state.display.fill_rectangle(x, y, border, h, Config.WHITE)
    state.display.fill_rectangle(x + w - border, y, border, h, Config.WHITE)
    text_w = sum(freesans20.get_ch(c)[2] for c in str(text))
    draw_text(text, x + (w - text_w) // 2, y + (h - state.font_height) // 2, freesans20, Config.WHITE, color)

def select_baudrate_screen():
    if not state.touch:
        logger.log("Touch not ready."); time.sleep(3); return Config.DEFAULT_BAUDRATE
    
    STATE_SELECT, STATE_CONFIRM = 1, 2
    current_state = STATE_SELECT; selected_baud = None
    
    btn_w, btn_h, spc_x, spc_y = 90, 45, 15, 20
    margin_x, margin_y = (state.display.width - 3*btn_w - 2*spc_x)//2, 50
    
    options = [
        {'val': 4800,   'rect': (margin_x, margin_y, btn_w, btn_h)},
        {'val': 9600,   'rect': (margin_x + btn_w + spc_x, margin_y, btn_w, btn_h)},
        {'val': 19200,  'rect': (margin_x + 2*(btn_w + spc_x), margin_y, btn_w, btn_h)},
        {'val': 38400,  'rect': (margin_x, margin_y + btn_h + spc_y, btn_w, btn_h)},
        {'val': 57600,  'rect': (margin_x + btn_w + spc_x, margin_y + btn_h + spc_y, btn_w, btn_h)},
        {'val': 115200, 'rect': (margin_x + 2*(btn_w + spc_x), margin_y + btn_h + spc_y, btn_w, btn_h)}
    ]
    
    confirm_btns = {
        'ok': {'txt': 'OK', 'rect': (60, 170, 80, 40), 'color': Config.GREEN},
        'cancel': {'txt': 'Cancel', 'rect': (180, 170, 80, 40), 'color': Config.RED}
    }
    
    def redraw_select_screen():
        state.display.clear(Config.BLACK)
        draw_text("Select UART Baud Rate", 20, 10, freesans20, Config.WHITE, Config.BLACK)
        for opt in options: draw_button(opt['rect'], Config.BLUE, str(opt['val']))
    
    def redraw_confirm_screen(baud):
        state.display.clear(Config.BLACK)
        draw_text("Set baudrate to", 40, 60, freesans20, Config.WHITE, Config.BLACK)
        draw_text(f"{baud}?", 40, 60 + state.font_height, freesans20, Config.WHITE, Config.BLACK)
        for btn in confirm_btns.values(): draw_button(btn['rect'], btn['color'], btn['txt'])
    
    redraw_select_screen()
    
    while True:
        if state.touch and state.touch.int_pin.value() == 0:
            coords = state.touch.get_touch()
            wait_for_pen_release()
            
            if coords:
                if current_state == STATE_SELECT:
                    for opt in options:
                        if is_touch_in_rect(coords, opt['rect']):
                            selected_baud = opt['val']; current_state = STATE_CONFIRM
                            redraw_confirm_screen(selected_baud); break
                elif current_state == STATE_CONFIRM:
                    if is_touch_in_rect(coords, confirm_btns['ok']['rect']): return selected_baud
                    elif is_touch_in_rect(coords, confirm_btns['cancel']['rect']):
                        current_state = STATE_SELECT; redraw_select_screen()
        time.sleep_ms(100)

# === [신규] 센서 인터벌 설정 화면 ===
async def select_interval_screen():
    if not state.touch: return None

    btn_w, btn_h, spc_x = 90, 60, 15
    margin_x, margin_y = (state.display.width - 3*btn_w - 2*spc_x)//2, 100

    options = {
        '10s': {'txt': '10sec', 'val': 10, 'rect': (margin_x, margin_y, btn_w, btn_h)},
        '1m': {'txt': '1min', 'val': 60, 'rect': (margin_x + btn_w + spc_x, margin_y, btn_w, btn_h)},
        'skip': {'txt': 'Skip', 'val': None, 'rect': (margin_x + 2*(btn_w + spc_x), margin_y, btn_w, btn_h)}
    }

    state.display.clear(Config.BLACK)
    draw_text("Changing Interval?", 40, 40, freesans20, Config.WHITE, Config.BLACK)
    for opt in options.values():
        draw_button(opt['rect'], Config.BLUE, opt['txt'])

    while True:
        if state.touch and state.touch.int_pin.value() == 0:
            coords = state.touch.get_touch()
            wait_for_pen_release()
            if coords:
                for opt in options.values():
                    if is_touch_in_rect(coords, opt['rect']):
                        return opt['val']
        await asyncio.sleep_ms(100)

# === [수정됨] 센서 인터벌 설정 로직 ===
async def set_sensor_interval(interval_sec):
    logger.log(f"Setting interval to {interval_sec}s...", clear=True)
    
    async def send_and_wait(cmd, expected_response, timeout_s=5):
        if state.uart2.any(): state.uart2.read()
        state.uart2.write(cmd + '\r\n')
        print(f"Sent: {cmd}")
        
        response_buffer = ""
        start_time = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), start_time) < timeout_s * 1000:
            if state.uart2.any():
                try:
                    response_buffer += state.uart2.read().decode('utf-8')
                    if expected_response in response_buffer:
                        print(f"Received: {response_buffer}")
                        return True
                except (UnicodeError, AttributeError):
                    pass
            await asyncio.sleep_ms(50)
        print(f"Timeout waiting for '{expected_response}'. Received: {response_buffer}")
        return False

    # 1. 센서 깨우기 (Enter)
    logger.log("1. Waking sensor...")
    if not await send_and_wait('\r', '!', timeout_s=3):
        logger.log("Failed to wake sensor."); time.sleep(2); return
    
    # 2. 패스키 설정
    logger.log("2. Setting Passkey...")
    if not await send_and_wait('Set Passkey(1)', '!', timeout_s=3):
        logger.log("Failed to set Passkey."); time.sleep(2); return

    # 3. 인터벌 변경
    logger.log(f"3. Setting Interval to {interval_sec}...")
    if not await send_and_wait(f'Set Interval({interval_sec})', '!', timeout_s=3):
        logger.log("Failed to set Interval."); time.sleep(2); return

    # 4. [수정됨] Save 및 Reset 단계 제거
    logger.log("Interval changed for this session.")
    time.sleep(2)


# === 비동기 작업들 ===
async def uart_reader():
    """UART 데이터 읽기 태스크"""
    buffer = bytearray()
    print("UART reader task started.")
    while state.system_running:
        try:
            if state.uart2 and state.uart2.any():
                buffer.extend(state.uart2.read())
                while b'\r\n' in buffer:
                    line, buffer = buffer.split(b'\r\n', 1)
                    try:
                        text = line.decode('utf-8').strip()
                        if text:
                            await state.data_queue.put((state.rtc.datetime(), state.voltage, state.adc_raw, text))
                            state.latest_uart_message = text
                    except UnicodeDecodeError: pass
            await asyncio.sleep_ms(Config.UART_READ_INTERVAL)
        except Exception as e:
            print(f"UART reader error: {e}"); await asyncio.sleep_ms(500)

async def sd_writer():
    """SD 카드 쓰기 태스크 (안정성 강화)"""
    print("SD writer task started.")
    log_batch = []
    
    while state.system_running:
        try:
            if state.sd_available and not state.data_queue.empty():
                log_item = await state.data_queue.get()
                log_batch.append(log_item)

            should_write = len(log_batch) >= Config.SD_BATCH_SIZE
            is_shutting_down = not state.system_running and log_batch

            if (should_write or is_shutting_down) and state.sd_available:
                log_string = ""
                for ts, volt, raw, data in log_batch:
                    ts_str = f"{ts[0]}-{ts[1]:02d}-{ts[2]:02d} {ts[4]:02d}:{ts[5]:02d}:{ts[6]:02d}"
                    log_string += f"{ts_str},{state.selected_baudrate},{volt:.2f},{raw},{data}\n"
                
                if sd_manager.write_log_batch(log_string):
                    print(f"Saved {len(log_batch)} logs to SD card.")
                    log_batch.clear()
                else:
                    print("SD write failed, batch retained for retry.")
                    await asyncio.sleep_ms(500)
            else:
                await asyncio.sleep_ms(Config.SD_WRITE_INTERVAL)

        except Exception as e:
            print(f"SD writer error: {e}")
            await asyncio.sleep_ms(500)

async def display_updater():
    """디스플레이 업데이트 태스크 (모든 그리기를 전담)"""
    print("Display updater task started.")
    while state.system_running:
        try:
            if state.display:
                state.display.fill_rectangle(0, 0, state.display.width, state.font_height * 2, Config.BLACK)
                
                ts = state.rtc.datetime()
                time_str = f"{ts[0]}-{ts[1]:02d}-{ts[2]:02d} {ts[4]:02d}:{ts[5]:02d}:{ts[6]:02d}"
                draw_text(time_str, 10, 0, freesans20, Config.CYAN, Config.BLACK)
                
                sd_txt = "SD:OK" if state.sd_available else "SD:--"
                draw_text(sd_txt, 250, 0, freesans20, Config.GREEN if state.sd_available else Config.ORANGE, Config.BLACK)
                
                if state.adc:
                    state.voltage, state.adc_raw = get_voltage_reading()
                    volt_str = f"V:{state.voltage:.2f} ({state.adc_raw})"
                    draw_text(volt_str, 10, state.font_height, freesans20, Config.GREEN, Config.BLACK)
                
                draw_text(f"B:{state.selected_baudrate}", 220, state.font_height, freesans20, Config.WHITE, Config.BLACK)

                data_y = state.font_height * 2
                data_h = state.display.height - (state.font_height * 3)
                state.display.fill_rectangle(0, data_y, state.display.width, data_h, Config.BLACK)
                if state.latest_uart_message:
                    draw_text(state.latest_uart_message, 10, data_y, freesans20, Config.WHITE, Config.BLACK)
                
                y_q = state.display.height - state.font_height
                state.display.fill_rectangle(0, y_q, state.display.width, state.font_height, Config.BLACK)
                draw_text(f"Queue: {state.data_queue.qsize()}", 10, y_q, freesans20, Config.YELLOW, Config.BLACK)

            await asyncio.sleep_ms(Config.DISPLAY_UPDATE_INTERVAL)
        except Exception as e:
            print(f"Display updater error: {e}"); await asyncio.sleep_ms(1000)

async def system_monitor():
    """시스템 모니터링 태스크"""
    print("System monitor task started.")
    while state.system_running:
        try:
            gc.collect()
            if not state.sd_available: sd_manager.check_and_mount()
            await asyncio.sleep(10)
        except Exception as e:
            print(f"System monitor error: {e}"); await asyncio.sleep(5)

# === 메인 함수 ===
async def main():
    print("=== ESP32 Data Logger Starting (Final Fixed) ===")
    try:
        if init_display():
            init_touch()
            sync_time_with_wifi()
            logger.log("Checking SD card...", clear=True)
            sd_manager.check_and_mount()
            logger.log("SD Card: Ready" if state.sd_available else "SD Card: Not found")
            time.sleep(2)
            
            if state.touch: 
                state.selected_baudrate = select_baudrate_screen()
            
            logger.log(f"Baud Rate set to:\n{state.selected_baudrate}", clear=True)
            time.sleep(2)
        
        # UART 초기화 (인터벌 설정 전)
        try:
            state.uart2 = UART(2, baudrate=state.selected_baudrate, tx=Pin(22), rx=Pin(27))
            print(f"UART initialized at {state.selected_baudrate} baud")
        except Exception as e: 
            print(f"UART initialization failed: {e}")
            logger.log("UART Init Failed!", clear=True); time.sleep(3)
            return # UART 없으면 진행 불가
        
        # [신규] 인터벌 설정 단계
        if state.touch:
            interval_to_set = await select_interval_screen()
            if interval_to_set is not None:
                await set_sensor_interval(interval_to_set)
        
        try:
            state.adc = ADC(Pin(35)); state.adc.atten(ADC.ATTN_11DB)
            print("ADC initialized")
        except Exception as e: print(f"ADC initialization failed: {e}")
        
        if state.display: state.display.clear(Config.BLACK)
        
        tasks = [asyncio.create_task(sd_writer()), asyncio.create_task(system_monitor())]
        if state.uart2: tasks.append(asyncio.create_task(uart_reader()))
        if state.display: tasks.append(asyncio.create_task(display_updater()))
        
        print(f"Started {len(tasks)} tasks - system running")
        await asyncio.gather(*tasks)
        
    except KeyboardInterrupt: print("Program interrupted by user")
    except Exception as e: print(f"Critical error in main: {e}")
    finally:
        state.system_running = False
        await asyncio.sleep_ms(500) 
        print("System cleanup completed")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        print(f"Fatal error: {e}"); time.sleep(5); reset()
