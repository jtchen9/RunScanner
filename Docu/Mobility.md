# Robot mobility: calibration and preflight

[Operations](Operations.md) · [Shared registry](../robot_mobility_calibration.json)

## Which checkout owns the calibration?

The fleet shares **one tracked file at the RunScanner repository root**. Keep its name
and location stable when reorganizing Python modules. The robot reads scanner_name.txt
to select one robots entry. The active drivetrain model is balanced_timed_v2.

| Operation | What changes |
|---|---|
| Manual calibration on a Pi | After final confirmation, updates that Pi's /opt/_RunScanner/robot_mobility_calibration.json and writes TestGyro/calibration/drivetrain_v2_result.json. |
| Offline history analysis on the SharedOffice development PC | RunNMS/tools/mobility_history_calibrate.py reads the trace and the sibling RunScanner checkout. Analysis writes nothing. |
| Confirmed history calibration on the PC | Replaces the local RunScanner JSON after checking for intervening edits. No robot receives the new file automatically. |
| Normal experiment | NMS issues physical distances and angles. The robot applies its own timing, alignment and turn margins. |

**SharedOffice paths** (settings under the history tool's main block):

    CALIBRATION_FILE = D:\Data\_Action\_RunScanner\robot_mobility_calibration.json
    HISTORY_FILES   = D:\Data\_Action\_RunNMS\mobilityTrace\output\mobility_trace.jsonl
    TREND_FILE      = D:\Data\_Action\_RunNMS\mobilityTrace\calibration_trend.txt

Do not move the JSON into a package or put a second editable copy in RunNMS.
A future path change requires coordinated changes to the loader, manual tools,
deployment and the offline writer. Preserve scanner identity files on each Pi.

## Choose the procedure

Run from /opt/_RunScanner with the robot idle. Keep the motors off during inspection.

| Need | Command |
|---|---|
| Display the accepted profile without moving | `python3 TestGyro/robot_mobility_calibrate.py --check` |
| Stationary checks only | `python3 TestGyro/robot_mobility_preflight.py --static-only` |
| Attended flat-floor checks | `python3 TestGyro/robot_mobility_preflight.py` |
| Include both ramp directions | `python3 TestGyro/robot_mobility_preflight.py --with-bump` |
| Establish a new baseline | `python3 TestGyro/robot_mobility_calibrate.py` |

NMS preparation requests health.check.static automatically. It does not verify
distance or traction. Preflight never saves calibration. A missing registry entry
requires first-time calibration; do not copy another robot's profile.

## Manual calibration

Use the experiment payload, normal battery arrangement, 9 V motor supply and
a clear measured lane. Inspect rollers, wheel attachment, wiring and camera mounts.
Use the same chassis reference point at both ends. Measure forward travel along
the intended line, lateral drift separately. Enter measured centimetres, not defaults.
For a new robot complete every section. For an existing robot check its displayed
identity before retaining any section.

1. Keep the chassis motionless for gyro bias. Repeat if disturbed.
2. Balance flat-floor right/M1 and left/M2 PWM. Confirm immediate startup on
   all wheels without a kick. Resolve binding or a stalled wheel before timing.
3. Return to the mark before each of two 9-second runs. The rate is 18 divided
   by the sum of both measured distances in metres. Verify against a 1 m command.
4. Mark the heading. For each direction enter the cumulative error over ten turns:
   positive for overshoot, negative for undershoot in that direction. Verify the
   compensated series separately. Keep the robot on the floor for turns.
5. Run a 12-second trial in each ramp direction, then a 2.15 m verification in each.
   Reposition at the correct launch mark each time. Each rate is 12 divided by
   measured metres. Reject a stall, unsafe drift or poor verification; the verification
   measurement does not automatically refit the rate. For drift prompts left/CCW is positive.
6. Review the summary before writing. Check the saved profile with --check.
   The existing travel_heading_offset_deg is preserved during manual calibration.

Standard preflight includes a lifted-wheel direction check, 10 cm startup, 1 m
travel and turns. The 1 m limits are 90–110 cm, heading within 5° and lateral
displacement within 10 cm. Bump preflight requires unassisted clearance and
target ±15 cm (200–230 cm at 2.15 m). These are acceptance limits, not targets.

## DemoRoom ramp

| Launch token / action | Start (m) | Heading / profile | Nominal landing (m) |
|---|---|---|---|
| IN2OUT / mobility.in2out | (9.1, 4.249) | 90° / positive_y | (9.1, 6.399) |
| OUT2IN / mobility.out2in | (9.1, 6.350) | 270° / negative_y | (9.1, 4.200) |

Use the same token in both coordinates of the preceding mobility.move, then the
matching macro with empty args. Regenerate numeric CSVs from the current DemoRoom
macro_policy.json. Keep the exact launch coordinates. Runtime requires an accepted
AprilTag pose with absolute X error ≤20 cm AND absolute Y error ≤30 cm.
The robot travels 2.15 m from the actual pose. Compare launch to first landing
before corrections. Landing gates are Y > 6.0 outward and Y < 4.6 inward.
Check physical wheel clearance as well. Do not multiply seconds_per_meter by
2.15/2.00: the requested distance already scales motor time.

## History correction and fleet synchronization

1. Select one robot and only traces recorded with its current hardware and
   calibration. Registration rotates the current trace into Archive. Do not
   reuse applied data, or mix data from before and after repairs or recalibration.
2. In VS Code explicitly set ROBOT, HISTORY_FILES and MODE = "analysis".
   Inspect sample counts. The default distance rule pools eligible flat and
   bump measurements, requires 16 moves and a median actual/requested ratio
   more than 3% from unity. It divides all three rates by that ratio.
   This cannot independently identify a ramp-only error.
3. Review CW and CCW margins separately. Composite turns cannot identify
   individual leg errors. Matched opposite-direction observations can help
   estimate persistent travel offset. Sparse evidence means hold, not zero error.
4. For a reviewed change use MODE = "calibration" and type the exact robot ID.
   Inspect APPLIED/HOLD in the trend file. If trend append fails after replacement,
   inspect the diff and record it manually; do not apply again.
5. For manual results from several Pis, preserve each local result first and merge
   only its robots[scanner] entry into the latest shared checkout. Never overwrite
   the whole fleet file with the last Pi's copy. Resolve local edits before pulling.
6. In RunScanner review git diff -- robot_mobility_calibration.json, confirm
   only intended robots changed, commit and push. Pull on each idle Pi and verify
   --check. A robot that has not pulled still uses its previous calibration.

## Fault isolation

With other bus users idle, check bus 1 for motor HAT 0x10 and IMU 0x68.
Seeing only 0x68 does not confirm motor communication. Inspect power, shared
ground, connectors and address before retrying. For repeated failures compare
open /dev/i2c-* handles on scanner-agent between completed moves, not during a
move. Stop on persistent I/O errors. For camera failures stop AV streaming,
check both connections and repeat static preflight.

The [AprilTag measurement workbook](../TestApriltag/6-1Day1Plan.xlsm) is for
camera distance and angle sweeps, not drivetrain calibration.

## Optional attended diagnostics

The production calibration and preflight commands above are unchanged.
For individual movement checks use tools/motion_diagnostic.py instead of
the former root robot_mobility_move_calibration.py, robot_mobility_turn_calibration.py
and robot_mobility_tmt_calibration.py. These are direct motor commands without
NMS path checks, AprilTag correction or a calibration save. Use an idle robot
on a clear floor. Do not use this tool as a substitute for script validation.

In VS Code set MODE and the values under __main__ on the Pi. The unmodified
file requests no motion. For SSH, the following are independent examples;
each immediately operates the robot:

    python3 tools/motion_diagnostic.py --distance 0.30 -b
    python3 tools/motion_diagnostic.py --angle 90 --csv --header
    python3 tools/motion_diagnostic.py --pre 90 --distance 0.30 --post -90 -b

Positive angles turn left. A negative standalone distance moves backward;
for a three-stage test use positive distance and --direction backward.
For forward ramp tests specify --move-profile bump_crossing_up or
bump_crossing_down explicitly. The obsolete ambiguous bump_crossing name is
not accepted. Reported motor distance is not a physical measurement.

The AprilTag calibration utilities now live beside the measurement workbook.
Their arguments are unchanged. Inspect them without starting capture:

    python3 TestApriltag/robot_mobility_apriltag_calibration_capture.py --help
    python3 TestApriltag/robot_mobility_apriltag_calibration_pose.py --help
    python3 TestApriltag/robot_mobility_tag_survey.py --help

The capture and survey utilities use the production snapshot script at the
repository root and the calibration pose script in TestApriltag. Stop AV
streaming before camera work. Production localization uses its own pose script.
