# GuardianStar ERD 2.1 交接与开工状态

依据 [ERD 2.1](erd.pdf) 第 5–8、18–20、23–25、31–33 页。树莓派 5 负责消息总线、定位上下文、安全中枢及播报调度。松果 CAM2 负责板载硬件。接线采用用户最后提供的排针和电平转换器原理图，具体接线见 [2.1 硬件接口](interface_contract_v2_1.md)。

| 负责人 | 现在可开发 | 实机联调依赖 |
| --- | --- | --- |
| （1）导航 API 与适老化转译 | 可以。语音入口、导航队列、GPS／家属配置查询、公交回调和播报入口已有约定，可先用定位和报文样例 | 地图服务凭证、332D RX/TX 网表确认、实机定位和播报 |
| （2）视觉定位与超声测距 | 可以。安全中枢已有避障结果和视觉状态入口，可先用录制帧、模拟回波和构造告警开发 | 松果固件和模型、ECHO 低压输出到 Pi 的网表与电平确认、时间同步、整链时延实测 |

上述状态是接口就绪判断。各服务的实际地址、授权信息和接线确认以联调环境为准。

## 共用通信约定

使用 RabbitMQ 中的持久化 direct exchange `guardianstar.intents`。消息为 UTF-8 JSON，逻辑路由键取 `intent`。发送端生成唯一 `trace_id`，同一事件重投沿用该标识。`raw_text` 为来源文本，传感器报文和内部事件可填空串。每个步骤输出新事件 ID，原请求关联标识放在 `slots.session_id` 等字段。

```json
{
  "trace_id": "req-nav-0001",
  "intent": "NAV_DESTINATION",
  "slots": { "destination": "人民医院" },
  "raw_text": "带我去人民医院"
}
```

每个负责模块可按目标队列声明 durable 队列和对应 binding。项目 [现有语音入口](../hardware/voice/README.md) 向导航队列发指令，[设备运行时](../hardware/guardian/runtime.py) 消费导航回传、公交和避障消息。消费端在成功处理后确认，重投时按事件 ID 去重。端侧调试地址默认 `http://127.0.0.1:8090`。通过 CAM2 专用链路访问时，配置树莓派绑定地址和 `cam_token`，请求携带 `Authorization: Bearer …`。

### 松果与树莓派的传输选项

- **已布 UART**。Pi UART0 对 CAM U2，115200、8N1。由松果桥接进程独占 U2。避障模块运行在 CAM 时，向同机 `http://127.0.0.1:8091/v1/obstacle` POST 原始 `Call_Application`，桥接进程负责 UART 转发。只有使用双方约定的联调串口设备后才打开该路径。
- **IP 回退**。Pi 支持同结构 `POST /v1/obstacle`，非本机请求须带 `cam_token`。直接以 RabbitMQ 投递也可，两个入口使用同一校验和安全处理。设备端音频、现场照片与普通播报 WAV 走 IP。
- **帧格式**。每帧 UTF-8 JSON 后加 LF，最多 2048 字节。`{"v":1,"id":"req-01","type":"call","payload":{...}}` 送避障或视觉状态。`type=sensor` 可送位置、SOS 或跌倒。树莓派返回 `{"v":1,"id":"req-01","type":"ack","ok":true}`。确认表示接收并处理事件入口，不代表喇叭已出声。重发不更新时间戳。

## （1）导航 API 与适老化转译

| 方向 | 意图或端点 | 约定 |
| --- | --- | --- |
| 语音 → 导航 | `guardianstar.app.navigation`，绑定 `NAV_HOME` 和 `NAV_DESTINATION` | 回家时 `slots={}`。指定目的地时 `slots.destination` 为用户说出的地名 |
| 导航 → 树莓派 | `GET /v1/navigation/context` | 返回 `position`、`home`、`destinations`、`guides`、`compass`、`profile_version`、`safety_busy` 和 `server_time_ms` |
| 导航 → 播报 | `NAV_SPEAK` | `slots.text` 是可直接播报的中文，建议携带 `expires_ms`，使用 Unix epoch 毫秒 |
| 导航 → 播报 | `NAV_PLAY_GUIDE` | `slots.guide_id` 取自上下文，端侧从同步缓存中播放已录制语音，缺录音时可读缓存文字 |
| 导航 → 公交 | `BUS_QUERY` | 必填 `line_name`，可带 `station_name`、`direction`。请先声明专用回调队列，并用 `reply_queue` 指定 |
| 导航 → 公交 | `BUS_TRIP_START`、`BUS_TRIP_BOARDED` | 前者提交 `line_name`、`direction` 和 `stops`，站点从上车站到下车站顺序排列，每项含 `name`、`position`。后者在上车确认后提交空 `slots` |
| 导航 → 轨迹 | `NAV_MILESTONE` | `slots.type` 记录业务节点，例如 `DEPARTURE`、`BUS_WAITING`、`SAFE_ARRIVAL`。可附 `timestamp_ms`、`position`、`text`、`session_id` |
| 导航 → 安全中枢 | `POSSIBLE_LOST` | 必填 `timestamp_ms`。可附 `position`、`metrics`、`session_id`。安全中枢负责同步家属端 |

导航上下文的位置格式为 `{"lat":36.2017,"lon":117.1202,"timestamp_ms":1796945400000}`。基准为 WGS84。超过定位有效期、未锁星或 GPS 链路断开时 `position=null`。`heading_deg` 可缺省，目前带 `heading_source="gnss_course"` 表示移动航向。低速或静止时，应由导航模块按速度／位移判断能否使用。`compass` 为 QMC5883L 最新原始 `x/y/z` 与采集时间，未配置、读取失败或超过 3 秒时为空。磁航向、安装和倾斜校准由接收方处理。`home.position` 可为空，`home.address` 可供地图服务地理编码。数据尚未同步时也可收到空目的地和语音列表。

`BUS_QUERY` 可回调 `guardianstar.reply.navigation.<调用方标识>`，前缀之后用英文字母、数字、下划线或短横线。回复为 `BUS_INFORMATION`，带原请求的 `trace_id`、`status`、`text`。有数据时附 `remain_stops`、`remain_mins`、`next_interval_mins`、`station_name`、`direction`，未知数值为 `null`。`status` 可为 `ok`、`clarify`、`unavailable`。不提供回调队列时，公交应用直接请求播报。

可以先用终端生成定位与导航样例。

```bash
python -m hardware.guardian.integration_demo nav-context
python -m hardware.guardian.integration_demo nav-destination
python -m hardware.guardian.integration_demo nav-speak
```

实机前，用合成路线验证明确目的地、回家、设施地标不可用时的步数指引、弱定位、偏航、公交切换和预录指引。接入实际地图服务后，按 ERD 以 3 秒作为单次地图请求超时。模型或地图提供者内部字段由负责模块转换成上述约定，应用入口可保持稳定。

## （2）视觉定位与超声测距

视觉推理、时空关联和 HC-SR04 采样由避障模块负责。模块内部可使用 `Target_Position` 记录 `class_id`、`bounding_box`、`confidence`、`track_id`。上总线前由避障模块决定风险等级、目标区位、应采取的动作及播报文字。

| 消息 | 字段 |
| --- | --- |
| `OBSTACLE_ALERT` | `timestamp_ms` 为实际检测时刻。`risk_level` 取 `HIGH` 或 `CRITICAL`。`category` 为障碍类别字符串。`zone` 取 `LEFT`、`CENTER`、`RIGHT`。`command` 取 `STOP`、`SLOW_DOWN`、`AVOID_LEFT`、`AVOID_RIGHT`。`tts_text` 是一句简短的中文口令 |
| `distance_m` | 有可关联的超声回波时为严格正值，单位米。没有有效回波或目标超出超声覆盖范围时为 `-1` |
| `VISUAL_STATUS` | `timestamp_ms` 加 `state`，状态为 `NORMAL`、`DEGRADED`、`OFFLINE`。`reason` 可填 `LOW_LIGHT`、`OCCLUDED` 等；树莓派最近接收值可从 `GET /v1/obstacles/status` 查询 |

两类消息由 `guardianstar.app.device-integration` 消费，绑定各自意图。树莓派对新鲜避障告警请求本地抢占播报，并可关联稍后的跌倒事件。检测至接收达到 `500 ms` 的告警丢弃。相同类别和区位在 3 秒内，若有效距离相差不足 0.3 米或两次均未知距离，会被抑制。采集端和树莓派须对时，时间戳来自采集时刻，不能在每次重发时更新。接线后还需测量到喇叭实际出声的时延。

可以先生成单条避障消息和降级状态。在台架 RabbitMQ 环境加 `--publish` 可投递到同一套队列。避障样例投递时会现场生成新时间戳。

```bash
python -m hardware.guardian.integration_demo obstacle
python -m hardware.guardian.integration_demo visual-degraded
```

验收包括约 1.5 米内多源告警、视觉降级后 1.2 米内纯超声告警、恢复融合、没有回波的 `-1`、乱序和过期报文、以及抢占普通语音。进入现场联调前，由硬件负责人确认 TRIG／ECHO 引脚、共地和 ECHO 电平保护。
