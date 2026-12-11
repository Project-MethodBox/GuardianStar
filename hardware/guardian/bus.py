"""RabbitMQ application consumer and integration topics."""

import json
import json

from ..voice.intent_router import publish_call
from .integration import EXCHANGE, INTEGRATION_KEYS, INTEGRATION_QUEUE, NAVIGATION_REPLY_PREFIX


class Bus:
    def __init__(self, url, applications):
        self.url = url
        self.applications = applications

    def publish(self, call):
        publish_call(self.url, EXCHANGE, self.applications[call.intent].queue, call)

    def reply(self, queue, payload):
        import pika

        if not isinstance(queue, str) or not queue.startswith(NAVIGATION_REPLY_PREFIX):
            raise ValueError("invalid navigation reply queue")
        params = pika.URLParameters(self.url)
        params.socket_timeout, params.stack_timeout, params.blocked_connection_timeout = 3, 5, 5
        with pika.BlockingConnection(params) as connection:
            channel = connection.channel()
            channel.confirm_delivery()
            channel.basic_publish(
                "", queue, json.dumps(payload, ensure_ascii=False).encode(),
                pika.BasicProperties(content_type="application/json", content_encoding="utf-8",
                                     correlation_id=payload["trace_id"]), mandatory=True,
            )

    def serve(self, stop, handle):
        import pika

        bindings = {}
        for intent, app in self.applications.items():
            if intent not in ("NAV_HOME", "NAV_DESTINATION"):
                bindings.setdefault(app.queue, set()).add(intent)
        bindings.setdefault(INTEGRATION_QUEUE, set()).update(INTEGRATION_KEYS)

        while not stop.is_set():
            try:
                params = pika.URLParameters(self.url)
                params.socket_timeout, params.stack_timeout, params.blocked_connection_timeout = 3, 5, 5
                with pika.BlockingConnection(params) as connection:
                    channel = connection.channel()
                    channel.exchange_declare(EXCHANGE, exchange_type="direct", durable=True)
                    channel.basic_qos(prefetch_count=1)

                    def received(ch, delivery, _properties, body):
                        try:
                            call = json.loads(body)
                            if call["intent"] != delivery.routing_key or not isinstance(call["slots"], dict):
                                raise ValueError("invalid call")
                            handle(call)
                        except (KeyError, TypeError, ValueError):
                            ch.basic_nack(delivery.delivery_tag, requeue=False)
                        except Exception as error:
                            print(f"处理应用调用失败（{type(error).__name__}）", flush=True)
                            ch.basic_nack(delivery.delivery_tag, requeue=True)
                            raise
                        else:
                            ch.basic_ack(delivery.delivery_tag)

                    for queue, intents in bindings.items():
                        channel.queue_declare(queue=queue, durable=True)
                        for intent in intents:
                            channel.queue_bind(queue, EXCHANGE, intent)
                        channel.basic_consume(queue, received)
                    while not stop.is_set():
                        connection.process_data_events(time_limit=0.5)
            except Exception as error:
                print(f"端侧消息总线重连（{type(error).__name__}）", flush=True)
                stop.wait(2)
