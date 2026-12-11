# GuardianStar 部署与联调

端侧程序在 `hardware`。云控与家属端在 `software`。两项外部分工见[交接说明](integration_handoff.md)，接线以[当前接线接口](interface_contract_v2_1.md)为准。

## 树莓派与松果

在树莓派 Raspberry Pi OS 64 位的项目根目录执行。

```bash
sudo apt install rabbitmq-server alsa-utils espeak-ng python3-venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r hardware/guardian/requirements.txt
python -m hardware.guardian
```

设备参数集中在 [settings.toml](../hardware/guardian/settings.toml)。密钥按 [local.example.toml](../hardware/guardian/local.example.toml) 建立本地配置。DeepSeek 可复用已存在的、被 Git 忽略的 `hardware/voice/local.toml`。非回环 HTTP 监听需要独立的 `cam_token`。云端地址使用 HTTPS，回环联调可以使用 HTTP。

CAM2 用支持 Python 3.11 和 MaixPy 的固件。按 [cam.example.toml](../hardware/guardian/cam.example.toml) 创建 CAM 本地配置，指定硬件串口和树莓派地址。在松果项目根目录运行。

```bash
python3 -m hardware.guardian.cam2_agent hardware/guardian/cam.local.toml
```

- **串口**。Pi UART0 和 CAM U2 用于短报文。设备名上机后填写。332D 的独立接收串口确认后另行填写。若在 Pi 与 CAM 之间配置了 IP 通道，运行时可传音频、现场 JPEG 和播报 WAV。
- **安全**。CAM 负责采样并在本地持久化未送达的事件。Pi 独立判断 SOS、跌倒确认、地理围栏和告警重播。可把 [CAM 服务模板](../hardware/guardian/deploy/guardian-cam.service) 部署到松果驻守。Pi 可用[设备服务模板](../hardware/guardian/deploy/guardian-edge.service)。
- **离线**。可在 Pi 预下载 [Vosk 中文模型](https://alphacephei.com/vosk/models)，设置 `audio.vosk_model_dir`。离线关键词和跌倒语音确认依赖这份模型。固定紧急播报走本地 `espeak-ng`。可预生成 CAM 断开 Pi 时使用的 `offline_sos_wav` 并随设备部署。警情通过 SQLite 保存，云端同步确认后停止重播。
- **播报**。正常情况下可把 `audio.voxcpm_endpoint` 指到 VoxCPM2 的 `/v1/audio/speech`。网络或模型服务暂不可用时改走本地合成。台架可用 `audio.output="alsa"`。现场画面更新在 CAM 端显式启用 `scene_updates`，只在告警未响应且云端可达时发送。
- **心率**。BLE 支持标准 Heart Rate Service。有效读数可在松果屏幕上显示，并每 5 分钟同步。阈值可由部署方配置。此功能上传设备读数和配置规则触发结果。
- **公交**。可配置 GTFS 静态 ZIP 加 GTFS-Realtime TripUpdates 地址，也支持自有 HTTPS JSON 数据源。JSON 接口收 `line_name`、可选站名和方向，以及可用的 `lat`／`lon`，返回 `candidates` 数组。每项含 `station_name`、`direction`、WGS84 `position`，以及可空的非负 `remain_mins`、`remain_stops`、`next_interval_mins`。无可用数据时会明确说明。

## ASP.NET 云控

用 .NET 10 启动 `software/GuardianStar.Cloud`，配置同一设备编号、两份不同的随机凭证和持久状态目录。`DeviceToken` 用于树莓派和授权的老人手机预案，`FamilyToken` 用于家属 App。`DeepSeekApiKey` 只供可选云端语音网关，现有树莓派主语音入口可直接调用 DeepSeek。短信／外呼及第三方推送通过可配置的 `AlertWebhook` HTTPS 地址接入，服务方应按 `Idempotency-Key` 去重。

```bash
dotnet run --project software/GuardianStar.Cloud --urls http://127.0.0.1:5080
```

实际手机连接使用 HTTPS/WSS。可用 [Nginx 示例](../software/GuardianStar.Cloud/nginx.conf.example)挂到已配置证书的域名。云控持久保存设备心跳、轨迹、家属资料、告警处理状态、记忆增量和周回忆录。家属端可以配置提醒日、联系资料和亲情音频。设备离线存储与云端补传为两套独立状态。

## 家属端和手机预案

```bash
dotnet workload install android
dotnet build software/GuardianStar.Family
```

可使用本机生成的[调试 APK](../software/GuardianStar.Family/bin/GuardianStar-Family-debug.apk)联调。构建产物由 Git 忽略。

在手机首次打开连接设置时填 HTTPS 服务地址、设备编号和家属密钥，并同意告警通知权限。手机预案需要单独填设备密钥。允许定位后可附上最近的有效手机位置。家属可查看告警、抓拍和近实时场景帧、轨迹与回忆录，确认已响应，或打开系统拨号器。手机预案可长按发送 SOS、保留失败的提交，以及将录音送云端转写。

### 本地测试

```bash
python -m unittest discover -s hardware/guardian/tests
dotnet build software/GuardianStar.Cloud
```

[RabbitMQ](https://www.rabbitmq.com/docs/confirms) · [GTFS-Realtime](https://gtfs.org/documentation/realtime/reference/) · [VoxCPM2 服务](https://github.com/vllm-project/vllm-omni/blob/main/recipes/OpenBMB/VoxCPM2.md) · [Android 工具链](https://learn.microsoft.com/dotnet/android/getting-started/installation/dependencies)
