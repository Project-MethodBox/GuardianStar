# 树莓派 5 · INMP441 麦克风输入

## 断电接线

| INMP441 | 树莓派 5 物理针脚 | 信号 |
| --- | ---: | --- |
| VDD | 1 | 3.3 V |
| GND | 6 | GND |
| SCK | 12 | BCM 18，树莓派输出 BCLK |
| WS | 35 | BCM 19，树莓派输出 LRCLK |
| SD | 38 | BCM 20，树莓派输入 I²S 数据 |
| L/R | 6 | 接地选左时隙，与默认配置一致 |

若模块引出了 CHIPEN，保持高电平使能。核对模块是否已有 SD 下拉和电源去耦。无 SD 下拉时，按手册在 SD 和 GND 间加 100 kΩ。当前 overlay 只占用 BCM 18、19、20，GPIO 复用集中在 overlay 的引脚组里。换脚时同步确认 RP1 的 I²S0 复用和接线。〔[INMP441 数据手册](https://invensense.tdk.com/wp-content/uploads/2015/02/INMP441.pdf#page=11)〕〔[RP1 引脚复用表](https://pip-assets.raspberrypi.com/categories/892-raspberry-pi-5/documents/RP-008370-DS-1-rp1-peripherals.pdf?disposition=inline#page=16)〕

## 在树莓派上启用声卡

在 Raspberry Pi OS（Python 3.11 或更新版本）上的项目根目录运行。

```bash
sudo apt install alsa-utils device-tree-compiler
dtc -@ -I dts -O dtb -o /tmp/guardianstar-inmp441.dtbo hardware/guardianstar-inmp441.dts
sudo install -m 644 /tmp/guardianstar-inmp441.dtbo /boot/firmware/overlays/guardianstar-inmp441.dtbo
```

在 `/boot/firmware/config.txt` 的 `[all]` 段中加入以下配置，重启后运行 `arecord -l`。如果系统有占用相同 I²S 引脚的其他声卡 overlay，先停用对应条目。〔[Raspberry Pi 设备树与 overlay](https://www.raspberrypi.com/documentation/computers/configuration.html#device-trees-overlays-and-parameters)〕

```ini
dtoverlay=guardianstar-inmp441
```

声卡 ID 默认应显示为 `GuardianStarMic`。如果实际 ID 或设备号不同，在 [microphone.toml](microphone.toml) 修改 `mic.alsa_device`，格式为 `hw:CARD=声卡ID,DEV=设备号`。若 L/R 接 3.3 V，则把同一文件的 `mic.channel` 改为 `right`。

## 录音自检

```bash
python3 hardware/microphone.py --seconds 5 --output guardianstar-mic.wav
```

录音时对着麦克风说话，再用 `aplay guardianstar-mic.wav` 试听。试听需要树莓派上有可用的 ALSA 播放设备，也可把文件放到另一台机器播放。WAV 应为 16 kHz、16 位、单声道，时长 5 秒。每次启动采集会先丢弃 300 ms，覆盖麦克风上电时的零输出区间。

声卡未出现时先核对 `config.txt` 和设备树加载状态。声卡已出现但录音静音时，核对 L/R 接法、SD 接线和 `mic.channel`。若有逻辑分析仪，采集期间可测 SCK 约 1.024 MHz、WS 约 16 kHz。

## 后续调用

从项目根目录导入 [microphone.py](microphone.py)。`open_microphone()` 在上下文内持续交付音频帧，每帧 20 ms、320 个样本、640 字节。字节格式为有符号小端 PCM16，供后续 VAD 或 ASR 读取。消费端应持续取帧，将耗时处理交给其他任务，避免 ALSA 缓冲区溢出。

```python
from hardware.microphone import MicrophoneConfig, open_microphone

with open_microphone(MicrophoneConfig.load()) as frames:
    frame = next(frames)
```
