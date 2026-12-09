# 守护星树莓派语音入口

树莓派从 INMP441 采集 16 kHz 单声道 PCM，WebRTC VAD 在本地截取一次发言。DeepSeek 接收这段 WAV 做语音转写，再根据应用注册表识别文本意图。有效请求进入端侧 RabbitMQ。对应 ERD §3.2.1、§6.6。

## 安装和运行

先完成 [INMP441 接线和 ALSA 验收](../microphone.md)。在树莓派上的项目根目录执行以下命令。需要 Raspberry Pi OS、Python 3.11 或以上版本和网络连接。

```bash
sudo apt install python3-venv alsa-utils
python3 -m venv hardware/voice/.venv
source hardware/voice/.venv/bin/activate
python -m pip install -r hardware/voice/requirements.txt
```

在树莓派的 `hardware/voice/local.toml` 中填写密钥，或设置 `DEEPSEEK_API_KEY` 环境变量。该文件已配置 Git 忽略。RabbitMQ 默认连本机，也可在同一文件的 `[rabbitmq]` 段设置 `url`，或用 `GUARDIANSTAR_AMQP_URL` 覆盖。环境变量优先。

```toml
[deepseek]
api_key = "在这里填写测试密钥"
```

| 入口 | 命令 |
| --- | --- |
| 麦克风联调，显示路由结果 | `python -m hardware.voice --dry-run` |
| 只转写录音 | `python -m hardware.voice --wav recording.wav --transcribe-only` |
| 文本联调，跳过麦克风与转写 | `python -m hardware.voice --text "带我回家" --dry-run` |
| 从麦克风转发到端侧 RabbitMQ | `python -m hardware.voice` |

默认每次运行监听一个指令。识别不清时把确认问题输出到终端，并再收一段回答。两轮结果仍不明确时输出 `clarify`，不发送应用调用。麦克风输入仅在显式运行时开启。网络断开时返回服务错误，语音转写与意图识别都需要访问 DeepSeek。各段时长和意图阈值见 [settings.toml](settings.toml)。

## 应用注册与投递

[applications.toml](applications.toml) 以意图名为主键。`description` 用于分类，`slots` 描述允许的参数及必填项、默认值、可选值和确认问题，`queue` 指向应用队列。新增或下线意图可通过修改表完成。语音入口要求意图唯一且模型分数至少为 0.85，再在本地验证注册表和槽位后投递。分数来自 DeepSeek 输出。

采用持久化 direct exchange `guardianstar.intents`。路由键取意图名。入口首次投递时声明并绑定应用队列，并等待 broker 确认。消费者读取对应队列的 UTF-8 JSON，可用 `trace_id` 去重。MQ 确认表示入队，业务处理由对应消费者完成。

```json
{
  "trace_id": "902da21f1213425a8958786ad502a741",
  "intent": "MSG_CONTACT",
  "slots": {"target_name": "大儿子", "content": "我到家了", "msg_type": "voice"},
  "raw_text": "帮我给大儿子发个我到家了"
}
```

外设告警由各自模块上报。此语音应用表覆盖导航、公交、亲情消息、亲情通话和陪聊的调用入口。

[DeepSeek ASR](https://api-docs.deepseek.com/guides/asr/) · [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) · [RabbitMQ 投递确认](https://www.rabbitmq.com/docs/confirms)
