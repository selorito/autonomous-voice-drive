# Toros — voice-controlled truck crane over CAN

[![ci](https://github.com/selorito/autonomous-voice-drive/actions/workflows/ci.yml/badge.svg)](https://github.com/selorito/autonomous-voice-drive/actions/workflows/ci.yml)
![ROS 2 Humble](https://img.shields.io/badge/ROS%202-Humble-22314E?logo=ros&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)
![ASR](https://img.shields.io/badge/ASR-Vosk%20%2B%20faster--whisper-412991)
![Gazebo](https://img.shields.io/badge/Sim-Gazebo%2011-F58113)
![CAN bus](https://img.shields.io/badge/CAN-DBC%20%2B%20vcan-0A7E8C)
![Offline](https://img.shields.io/badge/Internet-not%20required-2EA44F)

An MPG-style **truck-mounted telescopic crane** in Gazebo, commanded with **Turkish speech**, fully **offline**.
The voice module is an ECU on a CAN bus; the crane only moves through CAN frames defined in a DBC file.

"**Toros**, kırmızı kasayı sevkiyata taşı." → "Kırmızı kasa, sevkiyata. Onay?" → "Evet." → the crane drives,
sets the load on its own truck bed, drives again, lifts it off and places it — avoiding a light pole on the way.
"**Dur!**" at any moment stops it in ~0.2 s.

## Architecture

```mermaid
flowchart LR
  mic[Microphone 32 ms chunks] --> vad[Silero VAD + level gate]
  mic --> fast["Vosk small-tr<br/>grammar from sites.yaml<br/>(fast path, own thread)"]
  vad --> wh["Whisper small int8<br/>separate process,<br/>speculative decode"]
  fast -- '"dur" → ESTOP immediately' --> can
  fast --> dec{"decide()<br/>two independent checks"}
  wh --> dec
  dec -- "CRANE_CMD 0x100" --> can[(vcan0<br/>crane.dbc)]
  dec <-. "short question / beep / answer" .-> tts[TTS + barge-in]
  can --> ecu["can_bridge = Crane ECU<br/>dead-man heartbeat, FAULT, counter"]
  ecu --> ctrl["crane_controller<br/>planner + IK + collision (EDF)"]
  ctrl --> gz[Gazebo Classic 11]
  cam[Hook camera] --> vis[vision_core] --> ctrl
```

| Part | File | What it does |
|---|---|---|
| Listening | `audio_listener.py` | Silero VAD in 32 ms chunks, segmenter (500 ms end-of-speech), level gate against background babble, wake word gate |
| Fast path | `crane/fast_asr.py` | Vosk with a grammar generated from `sites.yaml` (Turkish case suffixes); sends ESTOP the moment "dur" is heard, also while the crane is talking |
| Verification | `crane/voice_crane.py` | Whisper small (greedy, own process) starts 200 ms into the silence; result reused if speech did not resume |
| Decision | `crane/hybrid.py` | Pure `decide(vosk, whisper)`: STOP from either; motion needs both recognizers to agree, or one recognizer plus the operator's spoken "evet" |
| Commands | `crane/crane_commands.py` | Fuzzy Turkish parsing: suffixes, consonant softening, negation, ambiguity, required verb |
| Bus | `crane/can/crane.dbc`, `can_bridge.py` | ESTOP 0x010 (lowest ID = highest priority), command, ACK with reason, status, joints, heartbeats |
| Planner | `crane/crane_controller.py` | drive → outriggers → pick (camera check) → truck bed → drive → place; every motion collision-checked |
| Collision | `crane/collision.py`, `obstacles.py` | Euclidean distance field + capsule model of boom and rope/load |
| Vision | `crane/vision_core.py` | Hook camera: segmentation, colour classes relative to local ground (shadow-robust), pixel → yard coordinates |

## Safety rules (each one has a test)

| # | Rule | Where | Test |
|---|---|---|---|
| 1 | "dur" needs no wake word, always wins; ESTOP is the lowest CAN ID | `parse`, `fast_asr`, `decide`, DBC | `test_core`, `test_hybrid`, `test_bargein` |
| 2 | Negated ("sakın taşıma") or ambiguous (two loads/areas) sentences never move the crane | `parse`, `decide` | `test_core::test_parse_no_motion`, `test_hybrid` |
| 3 | Not understood → nothing on CAN; motion needs **two independent checks** | `decide` | `test_hybrid::test_two_independent_checks` |
| 4 | Voice heartbeat lost 1 s → crane stops; controller silent 2 s → FAULT | `can_bridge` | — (Gazebo run) |
| 5 | The crane never drives with a load on the hook: it uses its own truck bed | `Plan.deliver` | `test_controller::test_move_via_truck_deck...` |
| 6 | Wrong load under the hook camera → task stops (`VISION_MISMATCH`) | `check_verify` | `test_controller::test_wrong_load_under_hook_stops_task` |
| + | Motion that would hit a building/pole/container is re-planned or rejected (`COLLISION`) | `Plan.move` | `test_collision`, `test_controller` |
| + | The crane does not stop itself when it says "Durduruldu." (self-echo rule) | `FastPath` | `test_bargein` |

## Latency: measured, bottleneck found, fixed

Every voice command is time-stamped stage by stage (`--latency-log`), and `crane/bench_latency.py` replays the
same recordings in real time through the real code path. All numbers below come from that bench
(synthetic Turkish test set, CPU i9-13900H, fake crane on a virtual CAN bus).

**Bottleneck.** The 600 ms end-of-speech wait was not the problem. Whisper's *temperature fallback* was:
the vocabulary hint in `initial_prompt` leaked into short or noisy audio ("iptal iptal iptal…"), Whisper saw a
repetition and re-decoded the same audio up to five more times with beam 5 — **20–30 s per command**. The same
leak turned "Toros." into "iptal, dur, dur" (a false ESTOP) and, in noise, "kırmızı kasa nerede?" into
"kırmızı kasayı depoya taşı" (a false *motion*). Fix: greedy decoding without fallback, Whisper in its own
process, speculative decoding during the silence, a prompt that lists only names, and a Vosk fast path.

| Metric | Target | Before | After |
|---|---|---|---|
| End of speech → command on CAN (no confirmation) | p50 ≈ 1 s | p50 17.7 s, p95 28.4 s | p50 1.0 s, p95 1.35 s ¹ |
| "dur" → ESTOP 0x010 | p95 ≤ 0.4 s | p50 1.9 s, p95 21.6 s | Vosk path p50 0.19 s, p95 0.20 s; 36/40 STOPs ≤ 0.4 s ² |
| Confirmed motion: end of command → question starts | — | ~2 s + Whisper | p50 0.48 s |
| "evet"/"hayır" answer recognised | — | p50 1.9 s | p50 0.48 s |
| Missed STOP (clean set) | 0 | 1 | 0 / 46 |
| False action (any condition) | 0 | 0 | 0 |

¹ Measured with the CPU at full clock, before the "two independent checks" rule (which adds no latency when both
recognizers agree). Gazebo running on the same laptop is still to be measured (`--can`).
² The other 4 are recovered by Whisper 2–5 s later (Vosk missed a very short or noisy "dur"): never missed,
but late. Whisper base instead of small was measured too: STOP p95 0.26 s, but 8 STOPs missed entirely and
accuracy 68 % instead of 85 %, so small stays the default.

Male voices matter most for this crane's operators, so they are reported separately:

| Clean set | n | accuracy | false action | missed STOP | false STOP | ESTOP p50 |
|---|---|---|---|---|---|---|
| male (Ahmet, edge-tts) | 57 | 81 % | 0 | 0 / 16 | 0 | 197 ms |
| male (Piper) | 31 | 77 % | 0 | 0 / 6 | 0 | 228 ms |
| female (Emel, edge-tts) | 117 | 88 % | 0 | 0 / 24 | 0 | 191 ms |

The remaining errors are almost all *refusals* ("Anlaşılmadı."), the safe side: Whisper writes "aleve" for
"al", or the two recognizers disagree and nothing is sent.

### Noise robustness

Noise is mixed at bench time with a fixed seed (`tests/audio/noise.py`): engine/hydraulic hum, babble of other
people talking, a reversing beeper.

70 files per condition (fixed sample), no confirmation step, accuracy-only mode:

| Noise | accuracy | false action | missed STOP | false STOP | male (Ahmet) accuracy |
|---|---|---|---|---|---|
| clean (all 205) | 84 % | 0 | 0 / 46 | 0 | 81 % |
| engine 20 dB | 66 % | 0 | 3 / 16 | 0 | 56 % |
| engine 10 dB | 59 % | 0 | 6 / 16 | 0 | 56 % |
| engine 5 dB | 56 % | 0 | 5 / 16 | 1 | 44 % |
| babble 20 dB | 63 % | 0 | 6 / 16 | 0 | 56 % |
| babble 10 dB | 41 % | 0 | 11 / 16 | 0 | 25 % |
| beeper 10 dB | 59 % | 0 | 5 / 16 | 0 | 50 % |
| beeper 5 dB | 57 % | 0 | 4 / 16 | 0 | 50 % |

What changed with this round of fixes (same conditions, before → after): false actions 2 → 0 (both at engine
5 dB, see the bottleneck story above); babble 20 dB accuracy 25 % → 63 % and missed STOP 14/15 → 6/16 thanks to
the level gate (background talk had kept the VAD open until the 8 s limit). Accuracy under engine/beeper noise
went down (e.g. engine 10 dB 75 % → 59 %): with the two-checks rule an unconfirmed command that only Whisper
understood is now refused instead of executed. With spoken confirmation those commands are asked, not refused.

**Open issue — STOP in noise.** Below ~20 dB SNR the Vosk small model rarely hears a short "dur", and Whisper
mangles it; 20–35 % of STOPs are missed in noise (none in clean audio). On a real crane the physical emergency
stop stays the primary stop; for voice the next steps are a dedicated keyword spotter trained on site noise and
a close-talking headset microphone (an SNR gain that matters more than any model change).

## Collision checking (EDF + capsules)

Following Ecker et al. 2025 (*Efficient Collision Detection for Long and Slender Robotic Links in Euclidean
Distance Fields*, forestry crane): static obstacles from `sites.yaml` are rasterised once into a 0.25 m voxel grid
and turned into a Euclidean distance field (`scipy.ndimage.distance_transform_edt`, cached as `.npy`). The boom
(pivot → tip, r = 0.35 m) and the rope with its load (tip → load bottom, r = half the load diagonal) are capsules
sampled along their axis with trilinear lookups. Loads on the yard move, so they are checked analytically.

Every planned motion is sampled at 20–50 poses. On a hit the planner tries, in order: turn the other way round,
raise the load (boom to 70°) and turn, park the truck ±2.5/4 m further along the road. If nothing works:
`COLLISION` on CAN (ACK value 10), spoken "Bu hareket bir engele çarpar, yapılmadı." and a red sphere in Gazebo
at the contact point.

This found a real bug: the main demo task (*red crate → shipping*) swung the boom through the light pole at
x = 32 m. The planner now parks 4 m off and turns the other way. No standard task is rejected.

| Method | One boom capsule (41 points) | One motion (~1700 points) | Scaling |
|---|---|---|---|
| EDF + capsules | 93 µs | 3.6 ms | independent of the number of obstacles |
| Sphere decomposition (analytic) | – | 114 ms | spheres × 72 primitives |

Same verdict on 40/40 random motions; the EDF missed no collision (it is conservative by half a voxel diagonal).
`python3 crane/bench_collision.py` reproduces the table.

## Run it

Ubuntu 22.04, ROS 2 Humble, Gazebo Classic 11.

```bash
sudo apt install ros-humble-gazebo-ros-pkgs libportaudio2 can-utils
pip install -r requirements.txt
# fast path model (~57 MB, not in git)
mkdir -p models && cd models
wget https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip
unzip vosk-model-small-tr-0.3.zip && rm vosk-model-small-tr-0.3.zip && cd ..

python3 crane/gen_world.py          # after changing sites.yaml or geometry
./crane/start_demo.sh               # vcan0 + Gazebo + controller + vision + Crane ECU
python3 crane/voice_crane.py        # "Toros, kırmızı kasayı sevkiyata taşı."  (--text: type instead)
candump vcan0 | python3 -m cantools decode crane/can/crane.dbc
```

Demo day runbook: [DEMO.md](DEMO.md). Optional echo cancellation for loudspeaker demos:
`./scripts/echo_cancel.sh on|off` (a headset or lapel mic is the main fix).

## Tests and benchmarks

```bash
pytest -q                                            # ~150 tests, < 60 s, no ROS needed (ROS stubs)
python3 crane/bench_latency.py --latency-log out.csv && python3 report.py out.csv
python3 crane/bench_latency.py --fast --noise motor:10,babble:10 --results r.csv && python3 report.py r.csv
python3 crane/bench_collision.py
python3 scripts/record_my_voice.py --speaker <name>  # record 30 real phrases into tests/audio
```

Test audio: `tests/audio/make_synthetic.py` (Piper) and `tests/audio/make_edge.py` (edge-tts neural voices,
3 speaking rates). Real recordings from `record_my_voice.py` go into the same manifest and the same report.

## Roadmap

- Real recordings from several operators (male voices first) and real engine noise; the synthetic set is a proxy
- Fine-tune Whisper and the Vosk acoustic model on site noise; a dedicated keyword spotter for "dur"
- Real CAN hardware (PCAN-USB) instead of vcan0; J1939-style addressing
- Port to Jetson (Whisper on GPU) so speech does not compete with the simulator for CPU
- Speaker verification: only authorised operators can command the crane
- Swept-volume collision checks for the truck body and moving loads; learned load detector instead of colour rules

---

## Earlier demo: voice-driven TurtleBot (frozen)

`voice_node.py` + `motion_node.py` drive a TurtleBot3 in Gazebo with Turkish commands (ileri git, sola dön,
dur, atölyeye git), with a watchdog, a lidar obstacle stop and negation/ambiguity rejection.

```bash
export TURTLEBOT3_MODEL=burger
ros2 launch launch/demo.launch.py
python3 voice_node.py
python3 collect_test.py --speaker <name> --noise <quiet|music>; python3 report.py
```
