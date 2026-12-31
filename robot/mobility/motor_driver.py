# -*- coding:utf-8 -*-
'''!
  @file  DFRobot_RaspberryPi_DC_Motor.py
  @brief  This is a raspberry PI DC motor drive board control library.
  @copyright  Copyright (c) 2010 DFRobot Co.Ltd (http://www.dfrobot.com)
  @license  The MIT License (MIT)
  @author  [tangjie](jie.tang@dfrobot.com)
  @version  V1.0.1
  @date  2022-04-19
  @url  https://github.com/DFRobot/DFRobot_RaspberryPi_Motor
'''

import time
import threading

# The production mobility handler and its motor primitives run synchronously.
# Evidence belongs to the executing command, never to a concurrent caller.
_stop_evidence = threading.local()


def reset_stop_evidence():
    _stop_evidence.confirmed = False


def all_channels_stopped():
    """Successful ALL stop writes since the last drive, not wheel telemetry."""
    return getattr(_stop_evidence, "confirmed", False)


# Select the driver library according to the type of development board
ROCK_PI_BOARD = 0
RASPBERRY_PI_BOARD = 1
THIS_BOARD_TYPE = RASPBERRY_PI_BOARD
try:
    with open('/proc/device-tree/model', 'r') as f:
        model = f.read()
        if 'ROCK PI' in model:
            THIS_BOARD_TYPE = ROCK_PI_BOARD
except:
    pass

class MotorWriteFailure(OSError):
  def __init__(self, reg, buf, cause):
    self.register = reg
    self.channel = {15: 1, 16: 1, 18: 2, 19: 2}.get(reg)
    self.operation = ('speed' if reg in (16, 19) else
                      'direction' if self.channel else 'configuration')
    self.requested = list(buf)
    super().__init__(getattr(cause, "errno", None),
                     f"motor {self.operation} channel={self.channel} "
                     f"reg={reg:#x} value={buf}: {cause}")


class DFRobot_DC_Motor:

  _STEPPER_COUNT = 1
  _MOTOR_COUNT = 2

  _REG_SLAVE_ADDR = 0x00
  _REG_PID = 0x01
  _REG_PVD = 0x02
  _REG_CTRL_MODE = 0x03
  _REG_ENCODER1_EN = 0x04
  _REG_ENCODER1_SPPED = 0x05
  _REG_ENCODER1_REDUCTION_RATIO = 0x07
  _REG_ENCODER2_EN = 0x09
  _REG_ENCODER2_SPEED = 0x0a
  _REG_ENCODER2_REDUCTION_RATIO = 0x0c
  _REG_MOTOR_PWM = 0x0e
  _REG_MOTOR1_ORIENTATION = 0x0f
  _REG_MOTOR1_SPEED = 0x10
  _REG_MOTOR2_ORIENTATION = 0x12
  _REG_MOTOR2_SPEED = 0x13

  _REG_DEF_PID = 0xdf
  _REG_DEF_VID = 0x10

  ''' Enum motor ID '''
  M1 = 0x01
  M2 = 0x02

  ''' Board status '''
  STA_OK = 0x00
  STA_ERR = 0x01
  STA_ERR_DEVICE_NOT_DETECTED = 0x02
  STA_ERR_SOFT_VERSION = 0x03
  STA_ERR_PARAMETER = 0x04

  ''' last operate status, users can use this variable to determine the result of a function call. '''
  last_operate_status = STA_OK

  ''' Board control mode '''
  _control_mode_dc_motor = 0x00
  _control_mode_stepper = 0x01

  ''' Orientation and global variables '''
  CW = 0x01     # clockwise
  CCW = 0x02    # countclockwise
  STOP = 0x05
  ALL = 0xffffffff
  
  def _write_bytes(self, reg, buf):
    pass
  
  def _read_bytes(self, reg, len):
    pass

  def __init__(self, addr):
    self._addr = addr

  def begin(self):
    '''!
      @brief    Board begin
      @return   Board status
    '''
    pid = self._read_bytes(self._REG_PID, 1)
    if self.last_operate_status != self.STA_OK:
      return self.last_operate_status
    vid = self._read_bytes(self._REG_PVD, 1)
    if self.last_operate_status == self.STA_OK:
      if pid[0] != self._REG_DEF_PID:
        self.last_operate_status = self.STA_ERR_DEVICE_NOT_DETECTED
      else:
        self._set_control_mode(self._control_mode_dc_motor)
        self.motor_stop(self.ALL)
        self.set_encoder_disable(self.ALL)
    return self.last_operate_status

  def set_addr(self, addr):
    '''!
      @brief Set board controler address, reboot module to make it effective
      @param address    Address to set, range in 1 to 127
    '''
    if addr < 1 or addr > 127:
      self.last_operate_status = self.STA_ERR_PARAMETER
      return
    self._write_bytes(self._REG_SLAVE_ADDR, [addr])

  def _set_control_mode(self, mode):
    self._write_bytes(self._REG_CTRL_MODE, [mode])

  def _parse_id(self, id):
    if id == self.ALL:
      return range(1, self._MOTOR_COUNT + 1)
    for i in id:
      if i < 1 or i > self._MOTOR_COUNT:
        self.last_operate_status = self.STA_ERR_PARAMETER
        return []
    return id

  def set_encoder_enable(self, id):
    '''!
      @brief Set dc motor encoder enable
      @param id   Encoder list, items in range 1 to 2, or id = self.ALL
    '''
    for i in self._parse_id(id):
      self._write_bytes(self._REG_ENCODER1_EN + 5 * (i - 1), [0x01])
  
  def set_encoder_disable(self, id):
    '''!
      @brief Set dc motor encoder disable
      @param id   Encoder list, items in range 1 to 2, or id = self.ALL
    '''
    for i in self._parse_id(id):
      self._write_bytes(self._REG_ENCODER1_EN + 5 * (i - 1), [0x00])

  def set_encoder_reduction_ratio(self, id, reduction_ratio):
    '''!
      @brief Set dc motor encoder reduction ratio
      @param id                Encoder list, items in range 1 to 2, or id = self.ALL
      @param reduction_ratio   Set dc motor encoder reduction ratio, range in 1 to 2000, (pulse per circle) = 16 * reduction_ratio * 2
    '''
    reduction_ratio = int(reduction_ratio)
    if reduction_ratio < 1 or reduction_ratio > 2000:
      self.last_operate_status = self.STA_ERR_PARAMETER
      return
    for i in self._parse_id(id):
      self._write_bytes(self._REG_ENCODER1_REDUCTION_RATIO + 5 * (i - 1), [reduction_ratio >> 8, reduction_ratio & 0xff])

  def get_encoder_speed(self, id):
    '''!
      @brief Get dc motor encoder speed, unit rpm
      @param id   Encoder list, items in range 1 to 2, or id = self.ALL
      @return   List of encoders speed
    '''
    l = []
    for i in self._parse_id(id):
      rslt = self._read_bytes(self._REG_ENCODER1_SPPED + 5 * (i - 1), 2)
      s = (rslt[0] << 8) | rslt[1]
      if s & 0x8000:
        s = - (0x10000 - s)
      l.append(s)
    return l

  def set_moter_pwm_frequency(self, frequency):
    '''!
      @brief Set dc motor pwm frequency
      @param frequency    Frequency to set, in range 100HZ to 12750HZ, otherwise no effective (actual frequency) = frequency - (frequency % 50)
    '''
    if frequency < 100 or frequency > 12750:
      self.last_operate_status = self.STA_ERR_PARAMETER
      return
    frequency = int(frequency / 50)
    self._write_bytes(self._REG_MOTOR_PWM, [frequency])
    time.sleep(0.1)

  def motor_movement(self, id, orientation, speed):
    '''!
      @brief Motor movement
      @param id             Motor list, items in range 1 to 2, or id = self.ALL
      @param orientation    Motor orientation, self.CW (clockwise) or self.CCW (counterclockwise)
      @param speed         Motor pwm duty cycle, in range 0 to 100, otherwise no effective
    '''
    reset_stop_evidence()
    channels = list(self._parse_id(id))
    if not channels or orientation not in (self.CW, self.CCW) or not 0 <= speed <= 100:
      self.last_operate_status = self.STA_ERR_PARAMETER
      raise ValueError("Invalid drive parameters")
    for i in channels:
      reg = self._REG_MOTOR1_ORIENTATION + (i - 1) * 3
      self._write_bytes(reg, [orientation])
      self._write_bytes(reg + 1, [int(speed), int((speed * 10) % 10)])

  def motor_stop(self, id):
    '''!
      @brief Motor stop
      @param id   Motor list, items in range 1 to 2, or id = self.ALL
    '''
    reset_stop_evidence()
    # A failed M1 STOP must never prevent the M2 STOP.
    failed = []
    for i in self._parse_id(id):
      try:
        self._write_bytes(self._REG_MOTOR1_ORIENTATION + 3 * (i - 1), [self.STOP])
        if self.last_operate_status != self.STA_OK:
          raise OSError("bad STOP status")
      except Exception as exc:
        failed.append((i, exc))
    if failed:
      self.last_operate_status = self.STA_ERR_DEVICE_NOT_DETECTED
      error = OSError(getattr(failed[0][1], "errno", None), f"Motor stop failed: {failed}")
      error.channels = [i for i, _ in failed]
      raise error from failed[0][1]
    if id == self.ALL:
      _stop_evidence.confirmed = True

  def detecte(self):
    '''!
      @brief    If you forget address you had set, use this to detecte them, must have class instance
      @return   Board list conformed
    '''
    l = []
    back = self._addr
    for i in range(1, 127):
      self._addr = i
      if self.begin() == self.STA_OK:
        l.append(i)
    for i in range(0, len(l)):
      l[i] = hex(l[i])
    self._addr = back
    self.last_operate_status = self.STA_OK
    return l

import smbus

class DFRobot_DC_Motor_IIC(DFRobot_DC_Motor):

  def __init__(self, bus_id, addr):
    '''!
      @param bus_id   Which bus to operate
      @oaram addr     Board controler address
    '''
    self._bus = smbus.SMBus(bus_id)
    try:
      DFRobot_DC_Motor.__init__(self, addr)
    except BaseException:
      self._bus.close()
      self._bus = None
      raise

  def _write_bytes(self, reg, buf):
    self.last_operate_status = self.STA_ERR_DEVICE_NOT_DETECTED
    # print("write byte: ", hex(reg), buf)
    try:
      self._bus.write_i2c_block_data(self._addr, reg, buf)
      self.last_operate_status = self.STA_OK
    except Exception as exc:
      raise MotorWriteFailure(reg, buf, exc) from exc

  def _read_bytes(self, reg, len):
    self.last_operate_status = self.STA_ERR_DEVICE_NOT_DETECTED
    try:
      rslt = self._bus.read_i2c_block_data(self._addr, reg, len)
      self.last_operate_status = self.STA_OK
      return rslt
    except OSError as exc:
      self.read_error = exc
      return [0] * len
