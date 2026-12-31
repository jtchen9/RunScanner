"""Run directly in a separate Python process. All I/O is simulated."""
if __name__ != '__main__':
    raise ImportError("Run python TestGyro/r04_sim.py in a separate process")

import contextlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules['robot'] = NS(__spec__=None, __name__="robot", __path__=[str(Path(sys.path[0])/'robot')])
sys.modules['robot.mobility'] = NS(__spec__=None, __name__="robot.mobility", __path__=[str(Path(sys.path[0])/'robot/mobility')])
sys.modules['robot'].mobility = sys.modules['robot.mobility']
sys.modules['tools'] = NS(mechanical_workload=NS(record=lambda **kw: None))
sys.modules['robot.mobility.vl53l1x'] = NS(check_blocked=lambda: False)
sys.modules['robot.mobility.calibration_registry'] = NS(
    MobilityCalibrationSnapshot=object, MobilityCalibrationError=ValueError,
    load_mobility_calibration=lambda: cal)


class Clock:
    t = 0.
    def monotonic(self):
        return self.t

    def sleep(self, sec):
        self.t += sec


class Bus:
    def __init__(self, *args):
        sim.opens += 1
        self.n = sim.opens
        if sim.fail_open and self.n > 1:
            raise OSError(5, 'open')

    def close(self):
        pass

    def read_i2c_block_data(self, addr, reg, length):
        if reg == sim.bad_id:
            raise OSError(110, 'PID')
        return [223 if reg == 1 else 16]

    def write_i2c_block_data(self, addr, reg, data):
        assert addr == 16
        kind = ('stop' if reg in (15, 18) and data == [5] else
                'drive' if reg >= 15 else 'config')
        sim.writes.append((kind, reg, data))
        code = sim.fault(self.n, kind, reg)
        clock.sleep(.100 if code == 110 else .0005)
        if code:
            raise OSError(code, 'motor fault')


class Imu:
    def __init__(self, i2c_bus):
        self._bus = i2c_bus
        self.index = 0
        sim.imus += 1

    def bank(self, num):
        self._bank = num

    def read(self, reg):
        return sim.range_bits if reg == 1 else 234

    def read_bytes(self, reg, count):
        assert (self._bank, reg, count) == (0, 55, 2)
        self.index += 1
        sim.reads += 1
        code = sim.gyro(sim.imus, self.index)
        clock.sleep(sim.latency)
        if code:
            raise OSError(code, 'gyro fault')
        return int(sim.rate * 131).to_bytes(2, 'big', signed=True)


sys.modules['smbus'] = NS(SMBus=Bus)
sys.modules['smbus2'] = NS(SMBus=Bus)
sys.modules['icm20948'] = NS(ICM20948=Imu)
from robot.mobility import motion as m, handlers as h, motion_io as diag

cal = NS(uses_balanced_timed_v2=True, turn_speed=40, turn_cw_stop_margin_deg=2,
         turn_ccw_stop_margin_deg=2, gz_bias=0, move_gz_bias=lambda p: 0,
         minimum_move_distance_m=.01, move_speeds=lambda p: (40,40),
         move_seconds_per_meter=lambda p: 1, heading_hold_kp=.8,
         heading_hold_deadband_deg=.5, heading_hold_max_correction=8,
         forward_kick_right_speed=40, forward_kick_left_speed=40, detail=lambda: '')


def reset():
    global sim, clock
    sim = NS(opens=0, imus=0, reads=0, writes=[], latency=.0005, rate=100,
             fault=lambda *args: 0, gyro=lambda *args: 0, range_bits=0,
             fail_open=False, bad_id=None)
    clock = m.time = diag.time = Clock()
    m._MOTOR_STOP_FAILURE_LATCHED = False
    m.reset_stop_evidence()
    diag.command_scope(lambda: None)()


class Tests(unittest.TestCase):
    def setUp(self):
        reset()

    def test_normal(self):
        for sign in (1,-1):
            sim.rate = sign * 100
            self.assertTrue(m.turn_signed(sign*45)[0])
        sim.rate = 0
        sim.writes.clear()
        self.assertTrue(m.move_forward(.14)[0])
        self.assertEqual(sum(k=='drive' for k,_,_ in sim.writes),12)
        self.assertTrue(m.move_backward(.1)[0])

    def test_drive_failures(self):
        for code in (121,110):
            for run in (lambda:m.move_forward(.14),lambda:m.move_backward(.14),
                        lambda:m.turn_signed(10),lambda:m.turn_signed(-60)):
                for pos in range(1,5):
                    reset()
                    def fault(bus,kind,reg):
                        if kind=='drive' and sum(k=='drive' for k,_,_ in sim.writes)==pos:
                            return code
                    sim.fault = fault
                    self.assertFalse(run()[0])
                    self.assertTrue(m.motor_stop_confirmed())
                    self.assertEqual(diag.stats()['motor_error_errno'],code)
                    self.assertEqual(sum(k=='drive' for k,_,_ in sim.writes),pos)
                    self.assertEqual([r for k,r,_ in sim.writes[-2:]], [15,18])

    def test_gyro(self):
        for errors in ([121,0],[121,121],[121,110],[110],[5],[121,0,121]):
            reset()
            sim.gyro=lambda n,i: errors[i-1] if i<=len(errors) else 0
            self.assertEqual(m.turn_signed(60)[0],errors==[121,0])
            self.assertEqual(sim.imus,1)
            self.assertEqual(diag.stats()['gyro_retry_count'],int(errors[0]==121))
            self.assertTrue(m.motor_stop_confirmed())
        reset()
        sim.latency=.006
        self.assertFalse(m.move_forward(.12)[0])
        self.assertFalse(diag.stats()['gyro_integration_valid'])

    def test_timestamps(self):
        imu=Imu(None)
        diag.prepare(imu)
        sim.rate=-20
        y=diag.Yaw(imu,1)
        self.assertEqual(y.sample('first')[0],0)
        clock.sleep(.05)
        sim.gyro=lambda n,i:121 if i==2 else 0
        self.assertAlmostEqual(y.sample('next')[0],-21*.053)
        clock.sleep(.061)
        with self.assertRaises(RuntimeError):
            y.sample('late')

    def test_near_cutoff(self):
        sim.gyro=lambda n,i:121 if i==14 else 0
        self.assertFalse(m.turn_signed(30)[0])
        self.assertEqual(diag.stats()['gyro_retry_count'],0)
        self.assertEqual(sim.imus,1)

    def test_initialization(self):
        for reg in (1,2,None):
            reset()
            sim.bad_id=reg
            sim.range_bits=2
            self.assertFalse(m.turn_signed(60)[0])
            self.assertFalse(any(k=='drive' for k,_,_ in sim.writes))
        for code in (121,110):
            reset()
            sim.fault=lambda b,k,r: code if len(sim.writes)==1 else 0
            self.assertEqual(m.move_backward(.1)[0],code==121)

    def test_command_budget(self):
        with tempfile.TemporaryDirectory() as d:
            h.STATE_PATH=Path(d)/'state'
            h.EVENT_LOG_PATH=Path(d)/'log'
            h.time=NS(sleep=clock.sleep,time=clock.monotonic)
            h._finalize_with_location=lambda *a: self.fail('unexpected capture')
            sim.gyro=lambda n,i:121 if i==1 else 0
            result=h._execute_turn_move_turn('mobility.move2scan',{},True,45,.15,45)
            self.assertFalse(result[0])
            report=h.get_mobility_report_payload()
            self.assertTrue(report['motor_stop_confirmed'])
            self.assertEqual(report['motion_io']['gyro_retry_count'],1)
            self.assertEqual(report['motion_io']['gyro_recovered_count'],1)
            self.assertEqual(report['last_error_code'],'MOVE_EXEC_FAIL')
            self.assertEqual(sim.imus,2)

    def test_stop(self):
        for reg in (15,18):
            for code,ms in ((121,4),(110,101.5)):
                reset()
                sim.fault=lambda b,k,r:code if r==reg and len(sim.writes)<=2 else 0
                m._safe_stop(m.DFRobot_DC_Motor_IIC(1,16))
                self.assertAlmostEqual(clock.t*1000,ms)
                self.assertEqual([r for k,r,_ in sim.writes],[15,18]*2)
        for fail in (True,False):
            reset()
            sim.fail_open=fail
            sim.fault=lambda b,k,r:121 if b==1 and clock.t < .55 else 0
            m._safe_stop(m.DFRobot_DC_Motor_IIC(1,16))
            self.assertTrue(m.motor_stop_confirmed())
            self.assertTrue(all(k=='stop' for k,_,_ in sim.writes))

    def test_sweep(self):
        for ms in range(1,801):
            reset()
            sim.fault=lambda b,k,r:121 if clock.t < ms/1000 else 0
            m._safe_stop(m.DFRobot_DC_Motor_IIC(1,16))
            self.assertTrue(m.motor_stop_confirmed())

    def test_heading_updates(self):
        for code in (121,110):
            for pos in range(5,13):
                reset()
                sim.fault=lambda b,k,r: code if k=='drive' and sum(
                    w[0]=='drive' for w in sim.writes)==pos else 0
                self.assertFalse(m.move_forward(.14)[0])
                self.assertEqual(sum(k=='drive' for k,_,_ in sim.writes),pos)
                self.assertTrue(m.motor_stop_confirmed())

    def test_late_stop(self):
        for run in (lambda:m.move_forward(.14),lambda:m.turn_signed(10)):
            reset()
            def fail_once(b,k,r):
                if k=='stop' and sim.writes[-2][0]=='drive':
                    return 110
            sim.fault=fail_once
            ok,msg=run()
            self.assertFalse(ok)
            self.assertIn('MOTOR_STOP_DELAYED',msg)
            self.assertEqual(sim.imus,1)
            self.assertTrue(m.motor_stop_confirmed())

    def test_terminal_stop(self):
        with tempfile.TemporaryDirectory() as d:
            h.STATE_PATH=Path(d)/'state'
            h.EVENT_LOG_PATH=Path(d)/'log'
            h.time=NS(sleep=clock.sleep,time=clock.monotonic)
            sim.fault=lambda b,k,r:121 if k=='stop' and any(
                w[0]=='drive' for w in sim.writes) else 0
            result=h._execute_turn_move_turn('mobility.move2scan',{},True,0,.15,45)
            self.assertFalse(result[0])
            report=h.get_mobility_report_payload()
            self.assertFalse(report['motor_stop_confirmed'])
            self.assertIn('CRITICAL_MOTOR_STOP_FAILED',report['last_error_detail'])
            self.assertFalse(m.turn_signed(90)[0])

    def test_slow_retry_and_bank(self):
        sim.gyro=lambda n,i:121 if i==1 else 0
        sim.latency=.002
        self.assertFalse(m.turn_signed(90)[0])
        self.assertEqual(sim.reads,2)
        reset()
        imu=Imu(None)
        imu._bank=2
        with self.assertRaises(RuntimeError):
            diag.Yaw(imu,0).sample('invalid')
        self.assertEqual(sim.reads,0)

    def test_latch(self):
        for code in (110,121):
            reset()
            sim.fault=lambda *args:code
            with self.assertRaises(m.MotorStopFailure):
                m._safe_stop(m.DFRobot_DC_Motor_IIC(1,16))
            self.assertFalse(m.motor_stop_confirmed())
            self.assertFalse(m.move_forward(.2)[0])
            self.assertTrue(all(k=='stop' for k,_,_ in sim.writes))


runner=unittest.TextTestRunner(stream=sys.stdout,verbosity=2)
with contextlib.redirect_stderr(io.StringIO()):
    result=runner.run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
sys.exit(not result.wasSuccessful())
