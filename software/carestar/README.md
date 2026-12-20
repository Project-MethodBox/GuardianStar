# 守护星 CareStar · 松果CAM (MaixCAM2) 首页与导航

面向老人的出行陪伴终端应用，运行在松果 CAM（MaixCAM2，640×480 触摸屏）上：
首页信息 + 语音/预设地点检索 + 步行与公共交通（公交/地铁）导航 + 公交站台信息页。

基于 MaixPy 4.12.6 与 maix_lvgl（LVGL 9.1）实现；新版界面按 `UI/用户界面.mxgp`（页面 3 步行导航 / 地铁or公交 / 选择目的地 / 为您查找到地点，640×480）。

## 松果 CAM 单板运行

只启动 CareStar 的 main.py，无需另开 board_main 或 RabbitMQ。安装 /root/models/sensevoice-maixcam2/model.mud 时使用板载 SenseVoice，按住说话、松手识别，最长录音 10 秒。没有该模型时使用在线转写。高德查询和复杂说法的模型提取需要联网。长按说“去中心医院”，转写完成后本地提取“中心医院”，通过进程内 LocalBus 派发 NAV_DESTINATION，导航订阅者异步查询高德，UI 线程接收结果。JSONL 仅用于记录，不重放。默认搜索城市为青岛，真机默认等待卫星定位。

## ATGM332D-5N-31 与板载 IMU 融合导航

松果 CAM2 直接读 GNSS，无需树莓派。按 [MaixPy UART 表](https://wiki.sipeed.com/maixpy/doc/zh/peripheral/uart.html)，模块 TX 接 B1（UART2 RX），GND 共地。只读时模块 RX 可留空，发配置命令时才需将 B0 接模块 RX。断电接线，先按转接板标识确认供电和串口电平。照片中的金属屏蔽罩型号无法确定转接板的输入电压。接好天线，确保没有其他进程占用 /dev/ttyS2。

[模块手册](https://atta.szlcsc.com/upload/public/pdf/source/20210825/C2887131_A54972CC8551F7E00EE71BBE049D5F41.pdf) 默认 9600、8N1、1 Hz。部署时同步复制 main.py、heading.py 和 alerts.py。[RMC](https://help.fieldsystems.trimble.com/mps566/nmea0183-messages-rmc.htm) 的地面航迹角以真北为 0°，顺时针增加。设备原地旋转、侧移或倒退时，行进方向不能代表镜头朝向。

- 真机直接运行 `python3 main.py`。无定位显示“等待定位”，定位后航迹不足显示“方向未知”。长按导航背景退出，公交站台页长按继续。
- 演示运行 `CARESTAR_NAV_DEMO=1 python3 main.py`，桌面预览默认演示。起点固定为青岛纺织谷，初始偏差 40°。仅切换导航，其他功能（含已配置的 SOS 和轨迹上报）仍可工作。
- 当前试验参数要求连续两次有效 RMC 间隔不超过 2.5 秒，速度均至少 2.5 km/h，航迹差不超过 25°。低速时停止用 GNSS 校正。GGA 仅更新位置。参数尚未实测，慢步行走可能无法显示方向。
- 设备应固定在身体上，首次校正时面朝行进方向直走。导航和跌倒检测共用一个 [Maix IMU](https://github.com/sipeed/MaixCDK/blob/main/components/ext_devs/ext_dev/include/maix_imu.hpp) 读取线程，未配置告警也能导航。陀螺仪角速度投影到加速度估计的竖直轴，静止时估计零偏。首次可靠航迹初始化朝向，此后每次按最短角差修正 35%。摄像头不参与航向估计。
- “融合朝向”最多维持至最后可靠航迹后 12 秒，期间可原地转身。IMU 采样间隔超过 0.2 秒时放弃积分，回退到两秒以内的有效移动航迹，标为“行进方向”。定位失效或超过 3 秒时暂停指引。快速倾斜、磁力计缺失时的惯性漂移、侧移和倒退都可能导致误差。
- 验收时在空旷安全场地对照已知南北方向，分别直行、停步、原地转身、反向行走，再断开数据源确认箭头消失。首次行走前原地转身不应生成绝对航向。完成校正后右转 90° 应使朝向顺时针增加约 90°，反向转回后应接近初值。当前未验证 GNSS 坐标与高德路线坐标的对齐，勿单独依赖箭头出行。

## 功能

- **首页**：实时时间、农历日期、天气（Open-Meteo，离线回退示例值）；右侧地点卡片轮播（菜市场 / 公园 / 天安门广场 / 医院，对应 `resource/` 图片，可滑动、点选、自动轮播）；左下角双环 +「今天想去哪儿？」。
- **长按「今天想去哪儿？」3 秒**：立即进入语音页并显示「正在连接」（板载 SenseVoice 模型启动时后台预加载，约 11 秒），就绪后切到「请说」，松手立即改为「请稍候」→ 实时转写（板载 SenseVoice 或 `MiniCPM-o-4.5-Realtime`）→ 本地提取地点（复杂说法使用 MiniCPM-V）→ 本地总线 → 高德检索。唯一结果直接导航，多个结果点选后导航；普通对话或无法识别等未进入地点选择时，回复显示后 **3 秒自动返回首页**（无需长按，界面不显示倒计时文字）。
- **长按右侧地点卡片 3 秒**：按住后左侧文字/元素与右侧其他卡片图片隐藏，左侧显示圆环倒计时与「准备为您带路」；满 3 秒以该卡片地点名为关键词直接查高德（同样进入地点列表 / 导航），提前松手恢复首页。
- **步行 + 公共交通导航**：高德公交路线规划（`direction/transit/integrated`，无公交方案回退步行）解析为步行段与乘车段：
  - 全屏摄像头实时画面作背景；
  - 左上角指示：转向箭头 + 大字（稍向右转 / 向右转 / 直行 / 请掉头）+ 距离与「前方左转/右转」；
  - 右上角**手电筒按钮**（70×70 图标按钮，启用摄像头时可用）：关=深色底白图标，开=**蓝底白图标**并打开板载补光灯；
  - 手电筒左侧**障碍物提醒卡片**：`minicpm-o5-realtime`（video 模式，每秒 1 帧画面 + 1 秒音频）持续检测前方路面，只有识别到**台阶**或**井盖**时才显示红色「小心台阶 / 小心井盖」并语音播报「请小心台阶 / 请小心井盖」（约 4 秒后自动隐藏）；
  - **超声波避障**：HC-SR04 接 MaixCAM2 排针 **A30/PWM6（TRIG）**、**A31/PWM7（ECHO）**，1.2 米内有障碍物时在障碍物提示区显示「遇障」并播报「前方有物，请您注意安全」；
  - **台阶识别（ONNX）**：步行导航时每 10 秒取一帧摄像头画面（缩放到 1280×720 RGB）调用 `assets/vision1.39Mv5.1.onnx`（由 `stairs_worker.py` 独立子进程完成单帧推理后立即退出以释放内存；onnxruntime CPU 单线程顺序执行、`nice` 低优先级；「与您聊」对话进行期间跳过识别，开始对话前主动终止识别子进程），模型 `terrain` 输出非 0 时视为前方有台阶，复用障碍物提醒卡片显示「小心台阶」并播报「请小心台阶」；
  - 指南针右上方**「与您聊」按钮**：黑底黑框白字 + 右侧蓝色双环；按住立即变蓝底白字，长按 1.2 秒开始语音对话（**不覆盖导航页**：导航途中不显示「正在连接 / 请说 / 请稍候」等状态文字，语音输入内容与回复文字直接显示在导航画面中部的半透明文字区，同时语音播报，**回复显示 5 秒后文字自动消失**）；对话接入 **MiniCPM-o-4.5-Realtime 实时语音模型**（全双工 WebSocket：系统提示词以 `You are a helpful assistant.` 开头并附带最近聊天记忆，按住说话时流式上传 16kHz 音频单元，松手后持续发送静音单元等待回复，按 `listen` 边界收尾；失败时回退板载 SenseVoice 转写 + 对话模型），聊天记忆保存在 `run/chat_memory.json`；选择目的地页不显示「与您聊」按钮；
  - 到达目的地后提示「目的地在您左侧/右侧」，约 6 秒后自动退出导航返回首页；
  - 底部白底黑刻度指南针条：15° 一刻度、30° 整数倍朝上（北/东/南/西 或角度），其余朝下交替，边界裁剪；黄色竖线标出目标方向；中间刻度贯穿整条刻度带，朝向对齐 ±5° 时变绿；
  - 真机使用 GNSS 和 IMU，左右滑动调方向仅供演示；
  - **长按屏幕约 1.2 秒跳过当前路段**（演示用）：直行 → 转弯 → 乘公交/地铁 → 下车步行……；最后一段到达后长按返回首页。
- **地铁 / 公交统一乘车页**：进入乘车段时自动关闭摄像头与手电筒，公交与地铁使用同一套大字适老化排版：大号线路标识 + 主题色徽标（如「1」+「号线」、「5」+「路」，青岛地铁按线路配色、公交绿色）、「开往 XX 方向」、「您在 XX 站上车」、「请坐 N 站」/「在 XX 站下车」；演示时长按屏幕可跳过本段（页面不再显示底部提示文字）。右下角与步行导航页同一位置保留「与您聊」按钮：长按变蓝后直接语音对话，**仅语音播报**回复，不在屏幕上显示文字。高德路线中同一段有多个公交选项时直接选择第一辆可到达的车。
- **语音播报（板载 TTS）**：使用板载 MeloTTS（`/root/models/melotts/melotts-zh.mud`）与 `audio.Player`，音量拉满并做软件增益放大；播报前自动把阿拉伯数字转成中文读法（如 170 → 一百七十）；步行播报优先使用高德标注转成「走到XX地标处 / 走到XX路口 / 走到红绿灯处」，高德完全无标注时改为「大约 N 步」；地点查找结果、地点列表提示、乘车段、到达目的地（含左/右侧）、到达公交站台等均会语音播报。应用启动后等界面、TTS、板载 ASR、联网服务与天气均就绪，主动播报一次「欢迎使用守护星智能导航助手！」。
- **公交站台信息页**：导航中 GPS 位置 40 米内有公交站时自动弹出，使用与地铁相同的统一大字乘车页（不再使用单独的自定义站台页）：多条线路时直接选择第一辆到站的车，显示线路、开往方向、上车站与「请上车」，并语音播报乘车信息；右下角同一位置有「与您聊」按钮，长按屏幕继续。
- **GPS**：UART2（B0/B1，9600 波特）读取 NMEA（RMC/GGA）；仅演示使用青岛纺织谷（36.145627, 120.377233），地点检索也带 `city=青岛`。

## 目录

```
carestar/
├── app.yaml            # MaixPy 应用信息
├── main.py             # 全部逻辑（首页 / 语音 / 地点检索 / 导航 / 公交页）
├── heading.py          # GNSS 航迹过滤、IMU 采样与航向融合
├── erd_protocol.py     # 与《守护星 ERD v2.1》对齐的消息结构与本地总线落盘
├── icon.png            # 应用图标
├── api_key.txt         # (本地，不入库) ModelBest API Key
├── amap_key.txt        # (本地，不入库) 高德 JS API Key + 安全密钥，各一行
├── o5_key.txt          # (本地，不入库) minicpm-o5-realtime 专用 Key
├── api_key.example.txt
├── amap_key.example.txt
├── o5_key.example.txt
├── assets/             # RGB565 原始位图（卡片、双环、箭头、公交/地铁图标、手电筒按钮两态）
└── run/erd_bus.jsonl   # (运行生成) ERD 对齐消息总线文件（JSON Lines）
```

## 板端部署

1. 把整个 `carestar/` 目录放到 `/maixapp/apps/carestar/`。
2. 板端安装 LVGL 绑定（需联网）：
   ```bash
   python3 -m pip install maix-lvgl==0.1.1
   ```
3. 填入密钥（不随仓库分发）：
   - `api_key.txt`：ModelBest 个人 API Key（一行）
   - `amap_key.txt`：高德开放平台 **Web端(JS API)** Key 与安全密钥，第 1 行 Key，第 2 行安全密钥
   - `o5_key.txt`：`minicpm-o5-realtime` 障碍物检测 Key（一行；也可用环境变量 `O5_API_KEY`）
4. 刷新应用列表：
   ```bash
   python3 /maixapp/apps/gen_app_info.py
   ```
5. 开机自启：`/maixapp/auto_start.txt` 写入 `carestar`（一行），重启 `launcher.service` 即直接进入守护星首页。
6. 直接调试（不经过启动器，先 `systemctl stop launcher.service`）：
   ```bash
   cd /maixapp/apps/carestar && python3 main.py
   ```

## GPS 模块接线（UART2）

| GPS 模块 | MaixCAM2（左侧 2×6P 2.54mm 排针） |
|---|---|
| VCC | 3V3（模块要求 5V 时接右侧排针 5V） |
| GND | GND |
| TXD | B1（UART2_RX） |
| RXD | B0（UART2_TX） |
| PPS | 不接（可选） |

波特率默认 9600。注意不要占用 UART4（A21/A22，MaixVision 通信口）与 UART0（调试串口）。

## 桌面预览（可选）

Windows/Linux 上安装 Python 3.13、`maix-lvgl==0.1.1`、`pillow` 后可直接 `python main.py` 以 SDL 窗口预览（桌面无 FreeType 时用 Pillow 渲染文字；无摄像头/GPS 时使用模拟状态）。

## 与 ERD v2.1 对齐的接口（队友对接）

`erd_protocol.py` 按《守护星项目 ERD v2.1》定义以下结构（均为普通 dict，字段名与 ERD 一致），并由 `main.py` 在对应业务节点调用 `publish()`，以 **JSON Lines** 追加写入 `/maixapp/apps/carestar/run/erd_bus.jsonl`（可用环境变量 `CARESTAR_ERD_FILE` 覆盖；写入失败回退 `/tmp/carestar_erd_bus.jsonl`），其他模块可直接 tail 或读取该文件：

| 业务 | ERD 结构 | 本应用写入时机 |
|---|---|---|
| 语音/地点检索 | `Call_Application { trace_id, intent="NAV_DESTINATION", slots={destination}, raw_text }` | 语音提取地点或长按卡片后发起检索时 |
| 主动避障 | `Call_Application { trace_id, intent="OBSTACLE_ALERT", slots=Emergency_Param }`，`Emergency_Param { trace_id, risk_level, category("steps"/"manhole"), distance_m(-1), zone("CENTER"), command("STOP"), tts_text, timestamp_ms }` | 检测到台阶/井盖并显示提醒时 |
| 公交预报 | `Bus_Information { trace_id, remain_stops, remain_mins, next_interval_mins }` | 公交站台信息页显示各线路参考到站时间时 |
| 语音播报 | `TTS_Calling_Param { trace_id, size, payload={tts_text}, tts_param={priority} }` | 每次 `_speak()` 播报时 |

另外 `erd_protocol.py` 还提供 `bus_param()`、`alert_param()`、`tts_calling_param()` 等构造函数，便于后续接入总线或云端时复用；`target_position` 等 YOLO 侧结构按 ERD 由视觉检测模块自行封装。

## 第三方服务

- ModelBest MAP：`MiniCPM-o-4.5-Realtime`（实时语音转写，WSS `/v1/realtime?mode=audio`）、`MiniCPM-V-4.7-35B-A3B`（地点提取）、`minicpm-o5-realtime`（障碍物检测，WSS `/v1/realtime?mode=video`，每秒 1 帧 + 1 秒音频）
- 高德地图 Web 服务：地点检索 `place/text`、周边公交站 `place/around`、步行 `direction/walking`、公交 `direction/transit/integrated`、公交线路 `bus/linename`
- 天气：Open-Meteo

## Luna 演示图谱 / 人生档案

演示档案是虚构的林秀兰，人生档案（life_archive.py + life_stories.txt）包含 11 位家人乡亲、7 个地点、10 件老物件、5 个年代篇章、47 段回忆和 240 条关系。使用仓库 hardware/guardian 下的 memory、storage、common 和板上的 cryptography，板端模块目录为 /root/guardianstar-merged。无需运行 board_main。独立数据目录为 /maixapp/apps/carestar/run/luna-demo-v1，不与其他档案合并。

首次安装可在 CareStar 目录执行 python3 seed_demo.py，已有节点时拒绝覆盖。将 run/luna-demo-v1/enabled 改名为 disabled 即可停用，改回即可恢复。请在实际使用者接手前停用虚构档案。勿提交 run 目录或设备密钥。

长按首页语音按钮说话，松开后等候；普通对话回复显示后 3 秒自动返回首页，再说下一句。三分钟内可用“后来呢/接着/还有呢”继续同一话题或沿“回望”关系续讲。示例提问包括“今天去哪里好”“我女儿叫什么”“我外孙女叫什么”“我在信用社第一天上班怎么样”“讲讲我结婚那年的事”“我年轻时在哪工作”“我有什么爱好”。摔倒日期固定为 2026-12-18，只有板上当地日期为 2026-12-19 才会用“昨天”作出提醒。明确说“去中心医院”仍走导航。这里使用本地加密图谱检索（两跳关系 + 禁忌词过滤）与话题规则生成回复，不自动写入新经历；「与您聊」在线模型会带上基础档案与相关往事要点。未命中的说法仍可能进入原有在线地点提取。

家属端“家人回忆”页读取云端 `GET /v1/devices/{id}/demo-memories`，对应云端状态目录的 `guardianstar.json.demo-graph.json`。部署云端前在 CareStar 目录执行：

    python3 life_archive.py --export-cloud-state /path/to/state/guardianstar.json

即可生成与手机端回忆页、章节筛选、搜索和关联回忆一致的数据。


## 跌倒、SOS 与云端同步

CareStar 复用 hardware/guardian 下的 common.py、integration.py、safety.py、storage.py。松果 CAM 的已安装模块路径为 /root/guardianstar-merged/hardware/guardian，也可以将 hardware 目录放在 CareStar 目录下。只启动 CareStar，不另起 board_main。没有配置时，程序记录“设备告警未启用”并继续运行其他功能。

1. 云端运行软件目录中的 GuardianStar.Cloud，配置 DeviceId、DeviceToken、FamilyToken，两个令牌必须不同且分别至少 24 个字符。使用 HTTPS，反向代理需要支持 /updates 的 WebSocket 升级。当前服务实例只接受一个 DeviceId。
2. 在 /maixapp/apps/carestar 下将 alerts.example.json 复制为 run/alerts.json，文件权限设为 600。填写 HTTPS 服务根地址、相同的设备编号和 DeviceToken，不要在板上保存 FamilyToken。SOS 按键码默认 352，需按实板核对。重启 CareStar。
3. Android 家属端在连接设置填入同一服务根地址、编号和 FamilyToken，保存并开启告警，允许通知；也可用绑定二维码自动填写。前台监护服务通过 WebSocket 收取事件，重新连接后从已保存的游标补收。若系统终止监护服务或关闭通知，不能保证实时弹出提醒。
4. IMU 上报疑似跌倒时，设备本地询问。15 秒内可通过原有语音入口说“我没事”取消，或说“救命”提前上报。恢复姿态并走动 5 步也可取消等待。超时仍未取消将发送疑似跌倒告警。SOS 键长按 2 秒直接上报。普通聊天和演示图谱中的摔倒记忆不触发通知。
5. 设备将事件先写入 run/alerts.sqlite3，再向 /v1/devices/{id}/sync 发送。除告警外，还会上报：有效 GPS 定位（10 秒一条轨迹，用于家属端历史轨迹页）、按家属配置围栏产生的越界告警、导航开始/到达里程碑（milestone）、以及语音“给女儿发消息说……”/“给女儿打电话”产生的亲情消息与联系请求。云端同步回复中的家属配置（联系人、围栏、禁忌词、每周回忆等）保存在本地 alerts.sqlite3 的 profile 中。只附加 30 秒内有效的 GPS 定位，不使用导航模拟坐标。该上报器不上传音频、照片或聊天记录。手动保护本地队列和云端状态文件，其中含敏感信息。网络恢复后重发未签收事件，云端按 event_id 去重。云端接收成功和家属响应分开处理，家属点击“确认已响应”后，云端发布 alert_ack，设备在下一轮同步时解除对应提醒。
6. 在仓库根目录用 Python 3.11+ 和 .NET 10 SDK 运行 python -m software.tests.alert_smoke。仅连接临时本机服务，使用随机令牌和独立数据库。该测试加载家属端的 AlertStream 与 AlertText，不需要实机。上板后用受控模拟信号验证实际 IMU 方向、按键码、语音响应时间、断网补发、Android 通知权限和确认回传，勿让真人模拟摔倒。

### 手机扫码绑定

家属端支持扫描二维码（格式 `GS1:<48 位十六进制>`）自动绑定。有两种方式获取绑定二维码：

- **设备屏幕**：在首页左上角时间/天气区域长按 3 秒，CareStar 向云端 `POST /v1/devices/{id}/pairing` 申请一次性绑定码并全屏显示二维码；轻触屏幕返回首页。
- **命令行/电脑**：在设备上执行以下命令，生成二维码图片供另一块屏幕或相册识别：

    python3 pairing.py --png run/pairing.png
    python3 pairing.py --svg run/pairing.svg

家属端可用“扫码绑定”直接扫描屏幕上的二维码，或保存图片后用“从相册识别”。绑定码 24 小时内有效、仅可使用一次，过期或使用后需重新申请；二维码只包含服务端下发的一次性码，不含 DeviceToken 或 FamilyToken。
