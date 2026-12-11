> 本页为 ERD 2.0 的树莓派直连台架草案。开发和接线优先参考 [2.1 硬件接口](interface_contract_v2_1.md) 与 [交接说明](integration_handoff.md)。

# GuardianStar 树莓派 5 硬件接口

状态为首轮联调草案。硬件接线尚未确认，本文的 BCM 编号、物理针脚和设备路径均为候选值。需求来自 [《守护星 ERD》v2.0](守护星ERD.pdf) §4.2.4 的 BOM 和参考接线图、§5.1 的性能与离线要求，以及 §6.2–6.8 的用例。物料表和参考接线图见 ERD 第 20、21 页。

## 需要几路接口

首轮采用松果 CAM 有线连接，树莓派 5 需要 **7 路外设接口**。40 针排针接 6 路，另用 1 个 USB-A 口接摄像头。树莓派自身使用 1 个 USB-C 供电口。

| 接口 | 路数 | 接入硬件 | 40 针排针信号线 |
| --- | ---: | --- | ---: |
| USB | 1 | 松果 CAM | 0 |
| I²C | 1 | MPU6050 六轴 IMU | 2 |
| I²S | 1 | INMP441 数字麦克风 | 3 |
| UART | 2 | GPS 定位模块和 SYN6288 各用一路 | 4 |
| GPIO | 2 | KY-050／HC-SR04 超声波用 TRIG、ECHO，KY-004 SOS 键用 1 根输入 | 3 |
| **合计** | **7** | **共接 7 个外设或套组** | **12** |

建议为 SYN6288 另留 1 根 §6.2 所需的 BUSY 状态线。它归入语音输出套组，**按带 BUSY 的方案预留 13 根排针信号线**。供电和接地针脚另计。PAM8406、3 W 扬声器接在 SYN6288 音频链上。云端业务首轮可走树莓派板载 Wi‑Fi，无需为它单独接一个外设。

## 候选引脚和配置变量

| 外设 | 树莓派侧信号 | 配置变量 | 候选 BCM | 物理针脚 | 连接关系 |
| --- | --- | --- | ---: | ---: | --- |
| MPU6050 | I²C1 SDA | `imu.sda_gpio` | 2 | 3 | 双向 ↔ SDA |
| MPU6050 | I²C1 SCL | `imu.scl_gpio` | 3 | 5 | 时钟 ↔ SCL |
| INMP441 | I²S BCLK | `mic.bclk_gpio` | 18 | 12 | 输出 → SCK |
| INMP441 | I²S LRCLK | `mic.lrclk_gpio` | 19 | 35 | 输出 → WS |
| INMP441 | I²S DIN | `mic.data_in_gpio` | 20 | 38 | 输入 ← SD |
| GPS | UART0 TX | `gps.tx_gpio` | 14 | 8 | 输出 → RX，按需用于配置 |
| GPS | UART0 RX | `gps.rx_gpio` | 15 | 10 | 输入 ← TX |
| SYN6288 | UART2 TX | `tts.tx_gpio` | 4 | 7 | 输出 → RXD |
| SYN6288 | UART2 RX | `tts.rx_gpio` | 5 | 29 | 输入 ← TXD |
| SYN6288 | BUSY | `tts.busy_gpio` | 27 | 13 | 输入 ← STATUS／BUSY，预留 |
| KY-050／HC-SR04 | TRIG | `ultrasonic.trig_gpio` | 23 | 16 | 输出 → TRIG |
| KY-050／HC-SR04 | ECHO | `ultrasonic.echo_gpio` | 24 | 18 | 输入 ← 降压后的 ECHO |
| KY-004 | SOS | `sos.gpio` | 17 | 11 | 输入 ← S，沿用 ERD 候选值 |

配置变量里的 GPIO 值使用 **BCM 编号**。物理针脚号只用于接线核对。上述分配依据 Raspberry Pi 5 的 RP1 复用表。更换 GPIO 前，同时检查排针位置、复用功能和 Device Tree 设置。〔[树莓派 GPIO 文档](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#gpio-and-the-40-pin-header)〕〔[RP1 外设手册表 4](https://pip-assets.raspberrypi.com/categories/892-raspberry-pi-5/documents/RP-008370-DS-1-rp1-peripherals.pdf?disposition=inline#page=16)〕

## 各接口需要确认的参数

后续开发把这些变量与上表的引脚集中放在**同一处硬件配置**。业务只按外设名称取配置。Linux 的 GPIO 控制器按 RP1 实际枚举结果识别，芯片编号随系统版本可能变化。UART、I²C、I²S 改脚时，还要同步修改 Raspberry Pi OS 的引脚复用或设备树，单改应用变量无法迁移总线。

| 外设 | 其他配置变量 | 初始值或确认方式 |
| --- | --- | --- |
| 松果 CAM | `camera.transport`、`camera.usb_match`、`camera.host`、`camera.port` | 候选为 USB 虚拟网卡。本机枚举后记录匹配条件，设备地址和业务服务端口联调时确认 |
| MPU6050 | `imu.i2c_device`、`imu.i2c_address` | I²C1，设备路径候选 `/dev/i2c-1`。7 位地址由 AD0 决定，低电平为 `0x68`，高电平为 `0x69` |
| INMP441 | `mic.alsa_device`、`mic.channel` | ALSA 采集设备上机确认。单麦可先将 L/R 接地选左槽 |
| GPS | `gps.serial_device`、`gps.baud_rate` | `uart0-pi5`，设备路径候选 `/dev/ttyAMA0`。波特率、串口帧格式及定位协议以采购模块资料为准 |
| SYN6288 | `tts.serial_device`、`tts.baud_rate`、`tts.busy_active_level` | `uart2-pi5`，设备路径候选 `/dev/ttyAMA2`。裸芯片默认 9600、8N1，BUSY 高有效。实际模块复核后填写 |
| KY-050／HC-SR04 | `ultrasonic.echo_timeout_ms` | 根据实测回波和测距范围设置超时。无有效回波时，按 ERD 上报 `distance_m = -1` |
| KY-004 | `sos.active_level`、`sos.hold_ms` | ERD 预期按下为低，持续 2000 ms 触发。配置前确认模块引脚和实测电平 |

- **松果 CAM。** ERD §6.2 写的是 USB 3.0，OpenBMB 标注的设备端能力是 **USB 2.0 Type‑C**。树莓派可使用一个 USB-A 主机口配数据线，CAM 端走 Device 模式。Sipeed 的 MaixCAM2 文档提供 NCM／RNDIS 虚拟网卡方案，需验证松果 CAM 的实际固件。检测结果、视觉可用状态、抓拍请求与图像均规划走同一条链路，实时视频也要实测。为本地避障保留断开互联网后仍可用的传输路径。〔[OpenBMB 松果 CAM 规格](https://openbmb.cn/docs/hardware/pineacam/introduction#硬件规格)〕〔[Sipeed MaixCAM2 快速开始](https://wiki.sipeed.com/maixpy/doc/en/README_MaixCAM2.html)〕
- **MPU6050 和 INMP441。** I²C 上拉接到 3.3 V 逻辑域，确认模块的上拉和供电。IMU 首轮以轮询读数为候选。麦克风用 3.3 V 供电，树莓派提供 BCLK 和 LRCLK，接收 SD。INMP441 使用 24 位数据和每帧 64 个 BCLK，采集驱动和声卡配置需在 Pi 5 上验证。若实际 I²S 复用同时占用 BCM 21，联调时也保留该脚。〔[TDK MPU6050 资料](https://www.invensense.tdk.com/en-us/search-result?query=6050)〕〔[TDK INMP441 数据手册](https://invensense.tdk.com/wp-content/uploads/2015/02/INMP441.pdf#page=5)〕
- **两路 UART。** TX 与 RX 交叉并共地。引脚使用 3.3 V 逻辑。GPS 模块的供电电压与 TX 电平须分别核对，定位数据还应区分未锁星和有效坐标。上机确认设备路径，并确保外设 UART 未被登录控制台或调试日志占用。Pi 5 的 `/dev/serial0` 默认可能指向独立调试串口，应按启用的外设 UART 配置设备路径。候选方案关闭 RTS／CTS，避免 UART0 的流控占用 SOS 的 BCM 17。〔[树莓派串口配置](https://www.raspberrypi.com/documentation/computers/configuration.html#primary-and-secondary-uarts)〕〔[树莓派 Device Tree overlay 说明](https://github.com/raspberrypi/firmware/blob/master/boot/overlays/README)〕
- **超声与 SOS。** ERD 的 HC-SR04 方案用 5 V 供电。ECHO 先经分压或电平转换，再接 RP1，并实测树莓派侧高电平落在 2.0–3.3 V 范围内。核验实际模块能否接受 3.3 V TRIG，以及测距超时能否正常退出。SOS 按键先验证空闲与按下电平和上拉，再验证短按、去抖及长按。遮挡镜头时，超声测距仍应独立工作。〔[ElecFreaks HC-SR04 数据手册](https://www.mouser.com/datasheet/2/813/HCSR04-1022824.pdf)〕〔[树莓派 RP1 GPIO 电气规格](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#rp1-products)〕〔[Joy-IT KY-004 模块手册](https://joy-it.net/files/files/Produkte/COM-KY004TM/COM-KY004TM_Manual_2024-05-06.pdf#page=2)〕
- **语音合成与功放。** BUSY 用于读状态，抢占由 UART 发送停止命令，再提交高优先级文本。采购时确认模块是否引出 3.3 V 兼容的 STATUS。只有 UART 状态时，需验证停止与重播是否满足延迟要求。若语音板只引出 BP0／BN0 差分扬声器输出，先确认电平和耦合方式，再接 PAM8406 的模拟输入。扬声器跨接功放同一声道的 +OUT 和 −OUT，两端均不可接地。〔[SYN6288 芯片数据手册](https://leap.tardate.com/audio/speechsynthesis/syn6288module/assets/SYN6288_Manual.pdf)〕〔[Diodes PAM8406 数据手册](https://www.diodes.com/datasheet/download/PAM8406.pdf)〕

## 供电与接线核对

树莓派 5 首轮按 USB-C 5 V／5 A PD 供电。GPIO 信号按 3.3 V 规划，5 V 仅用于相应外设供电支路。外设电源和信号应有共同的参考地，采用独立供电的功放也需按输入电路确定接地方式。松果 CAM 由 USB 取电前核算启动峰值。Pi 5 检测到 5 V／5 A 电源时，下游 USB 电流预算最高为 1.6 A，常见 3 A 电源下为 600 mA，风扇也共享此预算。联调时应在摄像头运行且功放播报时检查欠压和重启。〔[树莓派 5 规格](https://www.raspberrypi.com/products/raspberry-pi-5/)〕〔[树莓派 USB 供电预算](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#usb-power)〕

40 针排针的物理针脚 1、17 提供 3.3 V，2、4 提供 5 V，6、9、14 等为 GND。首轮可为 MPU6050、INMP441 和 SOS 模块分配 3.3 V 支路，为超声波分配 5 V 支路。GPS 和 SYN6288 按模块资料选供电。功放使用有足够余量的稳压支路，独立稳压电源的 5 V 输出与树莓派的 5 V 供电轨分别布线。〔[树莓派 40 针排针](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#gpio-and-the-40-pin-header)〕

ERD §5.1 的 3.7 V／5000 mAh 电池组标称约 18.5 Wh。以 6 小时续航计，理想平均功耗上限约为 3.1 W，升压损耗及可用容量会进一步压低预算。移动供电需按整机负载复测续航，台架联调先用稳定电源。

## 会影响接口数量的待确认项

| ERD 要求 | 对接口数量的影响 |
| --- | --- |
| §3.2.2 罗盘航向 | MPU6050 只有加速度计和陀螺仪。若需在静止或低速时获得绝对航向，可评估加装 I²C 磁力计，共用现有 I²C 两根线并确认地址和安装位置 |
| §6.5、§6.7 现场图片和实时视频 | 首轮按 BOM 共享 1 台松果 CAM，ERD 对前置和后置画面均有描述。若要求同机覆盖两个独立视角，需另计摄像头及接口 |
| §6.7 户外移动网络 | 台架用板载 Wi‑Fi，户外可先用手机热点验证。若量产要求设备独立接入移动网络，则另计蜂窝模块接口和供电，USB 型模块占用额外 1 个 USB-A 口 |
| §6.7 播放家属预录语音 | SYN6288 用于文字播报。若由树莓派播放录音或通话下行声音，需有 PCM 播放链路，可评估额外 USB 音频或相容的 I²S 输出及功放输入方案 |
| §6.5 离线持续蜂鸣 | 首轮验证语音套组的本地告警。若要求在 TTS 链路故障时仍能蜂鸣，需另计蜂鸣器、驱动和 1 根 GPIO 输出，或由独立安全控制器接管 |
| §3.2.5、§6.4 物理隔离 | 本文的直连方案用于树莓派台架。若跌倒与 SOS 要求在主控停机时仍能独立工作，须先确定辅控、供电及报警边界，再重算 IMU、按键和辅控到主控的接口 |

联调先确认各板的型号和版本、针脚顺序、供电电压及信号电平，再逐项检查串口、I²C、音频、按键和超声。最后在断网、摄像头失效和低优先级语音正在播放的条件下，验证本地告警与语音抢占，并按 ERD §5.1 实测避障事件到喇叭开始告警的端到端延迟，目标低于 500 ms。
