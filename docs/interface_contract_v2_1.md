# GuardianStar 当前接线接口

以当前会话中提供的带树莓派 40 针排针、电池供电板和双路电平转换器的接线图为硬件依据。[ERD 2.1](erd.pdf) 用于业务约定。[两组开发交接](integration_handoff.md)记录数据、队列与验收条件。

| 信号 | 当前图上可读的连接 | 软件接入与状态 |
| --- | --- | --- |
| Pi ↔ 松果 CAM | Pi 物理针脚 8／BCM14 TX → 松果左排母 U2R，松果 U2T → Pi 针脚 10／BCM15 RX。Pi 针脚 6 GND 与松果 GND 共地 | Pi UART0 和 CAM U2，候选 115200、8N1。分别设置 `cam_uart.serial_device`、`bridge_uart.serial_device`，避免串口控制台占用 |
| QMC5883L 指南针 | I²C SCL → Pi 针脚 5／BCM3，SDA → Pi 针脚 3／BCM2，DRDY → Pi 针脚 11／BCM17。模块供电取 Pi 3.3 V、与 Pi 共地 | 树莓派读 I²C1 原始磁场，地址候选 `0x0d`。首轮轮询状态寄存器，DRDY 硬件线保留。导航接收原始轴读数，安装方向和磁校准待实测 |
| ATGM332D GPS | 供电和地连 Pi。按图片追线，TXD 与 RXD 疑似被绕到同一条线上，当前图上看不到它接入 Pi 或 CAM 的独立 UART | 请硬件负责人用原理图网表确认并指定接收端。Pi 的针脚 8/10 已用于 CAM 串口。程序可按最终连接在 Pi 或 CAM 侧配置 GPS 串口，未接通时位置为 `null` |
| HC-SR04 TRIG | Pi 物理针脚 16／BCM23 → HC-SR04 TRIG | 避障模块使用独立的 `trig_gpio` 配置，候选值 23 |
| HC-SR04 ECHO | ECHO 接电平转换器 RXI2。按图片追线，另一侧 RXO2 疑似接到供电板左侧 GND，而 Pi 针脚 18／BCM24 未画到该线 | `echo_gpio` 保持未配置。上电前由硬件负责人核对网表，确认转换器低压输出真正接到 Pi 输入，并测量高电平 |
| DHT11 | S → Pi 物理针脚 7／BCM4，供电取外部供电板的 3.3 V 支路。图上地回 Pi GND | BCM4 保留给温湿度输入。是否接入测距补偿由避障负责人决定 |
| 摄像头、麦克风、IMU、SOS 键、扬声器 | 松果原生设备。旧版 INMP441、MPU6050、KY-004 和外置语音芯片属旧参考图内容 | CAM 模块读取原生外设。[INMP441 手册](../hardware/microphone.md)可继续用于树莓派台架 |
| 电平转换与供电 | 图上转换器 HV 接 5 V、LV 接 3.3 V、转换器 GND 接供电板 GND | 接线验收时确认供电板与 Pi、CAM 具有统一信号参考地，且 5 V ECHO 经过实际有效的 3.3 V 电平转换 |

## 两条通信路径

UART 用来传送定位、SOS、跌倒和避障等短事件。Pi 端使用 `uart0-pi5` 对应的实际设备路径，CAM 端按固件确认 U2 的实际设备。JSON 一行一帧，最大 2048 字节，带确认。GPIO 与设备路径均由配置决定。当前接线图未把 UART 之外的数据链路画进去。

录音、图片及扬声器 WAV 使用独立 IP 通道，可在同一私有 Wi‑Fi 网络或经验证的 USB 虚拟网卡上传输。UART 未连接时可在同一 IP 通道传送短事件。具体报文和开发样例见[交接说明](integration_handoff.md)。

[树莓派 5 串口配置](https://www.raspberrypi.com/documentation/computers/configuration.html#primary-and-secondary-uarts) · [QMC5883L 数据手册](https://www.qstcorp.com/upload/pdf/202512/13-52-04%20QMC5883L%20Datasheet%20Rev.%20B.pdf#page=19) · [松果 CAM 规格](https://openbmb.cn/docs/hardware/pineacam/introduction)
