# Camera, audio and voice operation

[Operations](Operations.md) · [Mobility](Mobility.md)

## Camera streaming and sound

Use an idle Pi. Stop AV streaming before camera health checks, AprilTag capture
or calibration. A busy camera can look like a disconnected camera.

| Agent action | Inputs and verification |
|---|---|
| av.stream.start | Select camera_role (front or rear), server, port, transport and path as needed. Check av/av_stream_config.json, scanner-avstream and the receiving player. |
| av.stream.stop | Verify the service released the camera before taking another snapshot. |
| audio.play / audio.stop | Supply a local file; check volume, audio_device and stop_existing. The playback PID is separate from the AV service. |
| tts.say | Supply text; check lead_silence_ms and volume if the first syllable is clipped. |

From /opt/_RunScanner test the audio device independently:

    mpv --ao=alsa --audio-device=alsa/default --no-video av/demo.mp3
    journalctl -b -u scanner-avstream -u scanner-voice -n 50 --no-pager

If playback works locally but the stream fails, inspect the selected video
device, server/path and transport. If only TTS fails, inspect av/tts_say.sh.
A service start alone does not verify playback or video at the receiver.

## Voice control

The desktop GUI and NMS agent can both affect listening. Use one controller
during diagnosis. Check scanner-voice, voice/voice_service.log, microphone
selection, the configured language model and the robot's registered callsign.

- voice.start accepts a mode, command script and conversation/LLM timeouts.
  voice.stop ends listening. Use voice.mode.set for a deliberate mode change.
- deaf ignores speech; name_listen waits for the callsign; conversation handles
  command phrases; llm delegates exchanges to the configured backend.
  For browser interaction return to deaf before switching to another mode.
- voice.script.set supplies commands. Check the validation rules in
  voice/voice_common.py before replacing a working script. Test the wake name
  and one local response before troubleshooting remote interaction.
- voice.llm.config.set concerns the llm block of voice_config.json. Verify
  the selected backend and connectivity separately from speech recognition.
  Keep credentials out of shared examples and logs.

## Recheck the browser microphone position

From the logged-in graphical session, after a window or scaling change:

    WID=$(cat /opt/_RunScanner/voice/llm_browser_wid.txt)
    xdotool windowactivate --sync "$WID"
    xdotool mousemove --sync --window "$WID" 0 0
    xdotool getmouselocation --shell
    sleep 5
    xdotool getmouselocation --shell

During the delay move the pointer over the microphone. Subtract the first
screen X/Y pair from the second to obtain the window-relative click coordinates.
Verify by moving without clicking first. Window decorations can shift the
origin; do not reuse coordinates from another desktop or an old window ID.
