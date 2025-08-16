# ili9341.py (최종 수정본)
"""ILI9341 LCD/Touch module."""
from time import sleep
from math import cos, sin, pi, radians
from sys import implementation
from framebuf import FrameBuffer, RGB565  # type: ignore
from micropython import const  # type: ignore


def color565(r, g, b):
    """Return RGB565 color value."""
    return (r & 0xf8) << 8 | (g & 0xfc) << 3 | b >> 3


class Display(object):
    """Serial interface for 16-bit color (5-6-5 RGB) IL9341 display."""
    # Command constants
    NOP = const(0x00); SWRESET = const(0x01); RDDID = const(0x04)
    RDDST = const(0x09); SLPIN = const(0x10); SLPOUT = const(0x11)
    PTLON = const(0x12); NORON = const(0x13); RDMODE = const(0x0A)
    RDMADCTL = const(0x0B); RDPIXFMT = const(0x0C); RDIMGFMT = const(0x0D)
    RDSELFDIAG = const(0x0F); INVOFF = const(0x20); INVON = const(0x21)
    GAMMASET = const(0x26); DISPLAY_OFF = const(0x28); DISPLAY_ON = const(0x29)
    SET_COLUMN = const(0x2A); SET_PAGE = const(0x2B); WRITE_RAM = const(0x2C)
    READ_RAM = const(0x2E); PTLAR = const(0x30); VSCRDEF = const(0x33)
    MADCTL = const(0x36); VSCRSADD = const(0x37); PIXFMT = const(0x3A)
    WRITE_DISPLAY_BRIGHTNESS = const(0x51); READ_DISPLAY_BRIGHTNESS = const(0x52)
    WRITE_CTRL_DISPLAY = const(0x53); READ_CTRL_DISPLAY = const(0x54)
    WRITE_CABC = const(0x55); READ_CABC = const(0x56)
    WRITE_CABC_MINIMUM = const(0x5E); READ_CABC_MINIMUM = const(0x5F)
    FRMCTR1 = const(0xB1); FRMCTR2 = const(0xB2); FRMCTR3 = const(0xB3)
    INVCTR = const(0xB4); DFUNCTR = const(0xB6); PWCTR1 = const(0xC0)
    PWCTR2 = const(0xC1); PWCTRA = const(0xCB); PWCTRB = const(0xCF)
    VMCTR1 = const(0xC5); VMCTR2 = const(0xC7); RDID1 = const(0xDA)
    RDID2 = const(0xDB); RDID3 = const(0xDC); RDID4 = const(0xDD)
    GMCTRP1 = const(0xE0); GMCTRN1 = const(0xE1); DTCA = const(0xE8)
    DTCB = const(0xEA); POSC = const(0xED); ENABLE3G = const(0xF2)
    PUMPRC = const(0xF7)

    MIRROR_ROTATE = {
        (False, 0): 0x80, (False, 90): 0xE0, (False, 180): 0x40,
        (False, 270): 0x20, (True, 0): 0xC0, (True, 90): 0x60,
        (True, 180): 0x00, (True, 270): 0xA0
    }

    def __init__(self, spi, cs, dc, rst, width=240, height=320, rotation=0,
                 mirror=False, bgr=True, gamma=True, x_offset=0, y_offset=0):
        self.spi = spi; self.cs = cs; self.dc = dc; self.rst = rst
        self.width = width; self.height = height
        if (mirror, rotation) not in self.MIRROR_ROTATE:
            raise ValueError('Rotation must be 0, 90, 180 or 270.')
        else:
            self.rotation = self.MIRROR_ROTATE[mirror, rotation]
            if bgr: self.rotation |= 0b00001000
        self.offset = bool(x_offset or y_offset)
        self.x_offset = x_offset; self.y_offset = y_offset
        if implementation.name == 'circuitpython':
            self.cs.switch_to_output(value=True)
            self.dc.switch_to_output(value=False)
            self.rst.switch_to_output(value=True)
            self.reset = self.reset_cpy; self.write_cmd = self.write_cmd_cpy
            self.write_data = self.write_data_cpy
        else:
            self.cs.init(self.cs.OUT, value=1); self.dc.init(self.dc.OUT, value=0)
            self.rst.init(self.rst.OUT, value=1); self.reset = self.reset_mpy
            self.write_cmd = self.write_cmd_mpy; self.write_data = self.write_data_mpy
        self.reset()
        self.write_cmd(self.SWRESET); sleep(.1)
        self.write_cmd(self.PWCTRB, 0x00, 0xC1, 0x30); self.write_cmd(self.POSC, 0x64, 0x03, 0x12, 0x81)
        self.write_cmd(self.DTCA, 0x85, 0x00, 0x78); self.write_cmd(self.PWCTRA, 0x39, 0x2C, 0x00, 0x34, 0x02)
        self.write_cmd(self.PUMPRC, 0x20); self.write_cmd(self.DTCB, 0x00, 0x00)
        self.write_cmd(self.PWCTR1, 0x23); self.write_cmd(self.PWCTR2, 0x10)
        self.write_cmd(self.VMCTR1, 0x3E, 0x28); self.write_cmd(self.VMCTR2, 0x86)
        self.write_cmd(self.MADCTL, self.rotation); self.write_cmd(self.VSCRSADD, 0x00)
        self.write_cmd(self.PIXFMT, 0x55); self.write_cmd(self.FRMCTR1, 0x00, 0x18)
        self.write_cmd(self.DFUNCTR, 0x08, 0x82, 0x27); self.write_cmd(self.ENABLE3G, 0x00)
        self.write_cmd(self.GAMMASET, 0x01)
        if gamma:
            self.write_cmd(self.GMCTRP1, 0x0F, 0x31, 0x2B, 0x0C, 0x0E, 0x08, 0x4E, 0xF1, 0x37, 0x07, 0x10, 0x03, 0x0E, 0x09, 0x00)
            self.write_cmd(self.GMCTRN1, 0x00, 0x0E, 0x14, 0x03, 0x11, 0x07, 0x31, 0xC1, 0x48, 0x08, 0x0F, 0x0C, 0x31, 0x36, 0x0F)
        self.write_cmd(self.SLPOUT); sleep(.1)
        self.write_cmd(self.DISPLAY_ON); sleep(.1)
        self.clear()

    def block(self, x0, y0, x1, y1, data):
        if self.offset:
            x0 += self.x_offset; x1 += self.x_offset
            y0 += self.y_offset; y1 += self.y_offset
        self.write_cmd(self.SET_COLUMN, x0 >> 8, x0 & 0xff, x1 >> 8, x1 & 0xff)
        self.write_cmd(self.SET_PAGE, y0 >> 8, y0 & 0xff, y1 >> 8, y1 & 0xff)
        self.write_cmd(self.WRITE_RAM); self.write_data(data)

    def clear(self, color=0, hlines=8):
        w = self.width; h = self.height
        assert hlines > 0 and h % hlines == 0, ("hlines must be a non-zero factor of height.")
        if color: line = color.to_bytes(2, 'big') * (w * hlines)
        else: line = bytearray(w * 2 * hlines)
        for y in range(0, h, hlines): self.block(0, y, w - 1, y + hlines - 1, line)

    def draw_sprite(self, buf, x, y, w, h):
        x2 = x + w - 1; y2 = y + h - 1
        if self.is_off_grid(x, y, x2, y2): return
        self.block(x, y, x2, y2, buf)

    def is_off_grid(self, xmin, ymin, xmax, ymax):
        if xmin < 0 or ymin < 0 or xmax >= self.width or ymax >= self.height:
            return True
        return False

    def reset_mpy(self): self.rst(0); sleep(.05); self.rst(1); sleep(.05)

    def write_cmd_mpy(self, command, *args):
        self.dc(0); self.cs(0)
        self.spi.write(bytearray([command]))
        self.cs(1)
        if len(args) > 0: self.write_data(bytearray(args))

    def write_data_mpy(self, data): self.dc(1); self.cs(0); self.spi.write(data); self.cs(1)
    
    # ... Other drawing functions like fill_circle etc. can be added here if needed ...
    def fill_circle(self, x0, y0, r, color):
        f = 1 - r; dx = 1; dy = -r - r; x = 0; y = r
        self.fill_rectangle(x0, y0 - r, 1, 2 * r + 1, color)
        while x < y:
            if f >= 0: y -= 1; dy += 2; f += dy
            x += 1; dx += 2; f += dx
            self.fill_rectangle(x0 + x, y0 - y, 1, 2 * y + 1, color)
            self.fill_rectangle(x0 - x, y0 - y, 1, 2 * y + 1, color)
            self.fill_rectangle(x0 + y, y0 - x, 1, 2 * x + 1, color)
            self.fill_rectangle(x0 - y, y0 - x, 1, 2 * x + 1, color)
            
    def fill_rectangle(self, x, y, w, h, color):
        if self.is_off_grid(x, y, x + w - 1, y + h - 1): return
        line = color.to_bytes(2, 'big') * (w * 8)
        for i in range(y, y + h, 8):
            if i + 7 > y + h -1 :
                self.block(x, i, x + w - 1, y + h - 1, color.to_bytes(2, 'big') * (w*(h-i+y)))
            else :
                self.block(x, i, x + w - 1, i + 7, line)