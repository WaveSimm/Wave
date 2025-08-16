# ntptime.py (수정된 버전)

import socket
import struct
import time
import machine

# (date(2000, 1, 1) - date(1900, 1, 1)).days * 24*60*60
NTP_DELTA = 3155673600

host = "pool.ntp.org"

# 이름 충돌을 피하기 위해 함수 이름을 time() -> get_ntp_time() 으로 변경
def get_ntp_time():
    NTP_QUERY = bytearray(48)
    NTP_QUERY[0] = 0x1B
    try:
        addr = socket.getaddrinfo(host, 123)[0][-1]
    except OSError as e:
        print(f"ntptime: DNS lookup for {host} failed: {e}")
        return 0
        
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(2)
        s.sendto(NTP_QUERY, addr)
        msg = s.recv(48)
    finally:
        s.close()
        
    val = struct.unpack("!I", msg[40:44])[0]
    return val - NTP_DELTA

def settime():
    # 변경된 함수 이름으로 호출
    t = get_ntp_time()
    if t == 0:
        print("ntptime: Failed to get time from server.")
        return
        
    # time 모듈과 이름이 충돌하지 않으므로 정상 작동
    tm = time.localtime(t)
    machine.RTC().datetime((tm[0], tm[1], tm[2], tm[6], tm[3], tm[4], tm[5], 0))