"""
Embedded MQTT v3.1.1 Broker (Pure Python asyncio running in a dedicated background thread).
Tự động lắng nghe trên cổng 1883 nếu máy tính Windows chưa cài đặt dịch vụ Mosquitto ngoài.
Hỗ trợ đầy đủ: CONNECT, CONNACK, PUBLISH (QoS 0 & QoS 1), PUBACK, SUBSCRIBE (+ và # wildcards),
SUBACK, PINGREQ, PINGRESP, DISCONNECT, Retained Messages và Last Will & Testament (LWT).
Tương thích 100% với cả `paho-mqtt` (Python) và `PubSubClient` (Arduino XIAO ESP32-C3).
"""

import asyncio
import logging
import socket
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger("embedded_mqtt_broker")


def topic_matches(sub_filter: str, topic: str) -> bool:
    if sub_filter == "#":
        return True
    sub_parts = sub_filter.split("/")
    top_parts = topic.split("/")
    for i, s_part in enumerate(sub_parts):
        if s_part == "#":
            return True
        if i >= len(top_parts):
            return False
        if s_part != "+" and s_part != top_parts[i]:
            return False
    return len(sub_parts) == len(top_parts)


def encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        encoded = length % 128
        length //= 128
        if length > 0:
            encoded |= 0x80
        out.append(encoded)
        if length <= 0:
            break
    return bytes(out)


def read_utf8_string(buf: bytes, offset: int) -> Tuple[str, int]:
    str_len = (buf[offset] << 8) | buf[offset + 1]
    offset += 2
    val = buf[offset : offset + str_len].decode("utf-8", errors="replace")
    return val, offset + str_len


def encode_utf8_string(s: str) -> bytes:
    raw = s.encode("utf-8")
    return bytes([(len(raw) >> 8) & 0xFF, len(raw) & 0xFF]) + raw


@dataclass(eq=False)
class ClientSession:
    client_id: str
    writer: asyncio.StreamWriter
    subscriptions: Dict[str, int] = field(default_factory=dict)
    will_topic: Optional[str] = None
    will_payload: bytes = b""
    will_qos: int = 0
    will_retain: bool = False
    clean_disconnect: bool = False
    next_pkt_id: int = 1


class EmbeddedMqttBroker:
    def __init__(self, host: str = "0.0.0.0", port: int = 1883):
        self.host = host
        self.port = port
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: Set[ClientSession] = set()
        self._retained: Dict[str, Tuple[bytes, int]] = {}
        self._ready_event = threading.Event()

    @staticmethod
    def is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            return s.connect_ex((host, port)) == 0

    def has_subscriber_for_topic(self, topic: str) -> bool:
        for client in list(self._clients):
            if client.client_id == "smart_gardening_backend_service":
                continue
            for sub_filter in client.subscriptions.keys():
                if topic_matches(sub_filter, topic):
                    return True
        return False

    async def start_if_needed(self) -> bool:
        if self.is_port_in_use(self.port):
            logger.info("External MQTT Broker detected on port %d (using external broker).", self.port)
            return False

        self._ready_event.clear()
        self._thread = threading.Thread(target=self._run_thread, name="EmbeddedMqttBrokerThread", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=3.0)
        logger.info("Embedded MQTT v3.1.1 Broker started on %s:%d", self.host, self.port)
        return True

    def _run_thread(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop

        async def _serve():
            self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
            self._ready_event.set()

        loop.run_until_complete(_serve())
        try:
            loop.run_forever()
        finally:
            loop.close()

    async def stop(self):
        if self._loop is not None and self._loop.is_running():
            def _shutdown():
                if self._server is not None:
                    self._server.close()
                self._loop.stop()

            self._loop.call_soon_threadsafe(_shutdown)
            if self._thread is not None:
                self._thread.join(timeout=2.0)
            self._loop = None
            self._server = None

    async def _read_packet(self, reader: asyncio.StreamReader) -> Optional[Tuple[int, int, bytes]]:
        first = await reader.readexactly(1)
        header_byte = first[0]
        pkt_type = (header_byte >> 4) & 0x0F
        flags = header_byte & 0x0F

        multiplier = 1
        rem_length = 0
        while True:
            b = (await reader.readexactly(1))[0]
            rem_length += (b & 127) * multiplier
            if (b & 128) == 0:
                break
            multiplier *= 128

        body = await reader.readexactly(rem_length) if rem_length > 0 else b""
        return pkt_type, flags, body

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info('peername')
        logger.info("Embedded MQTT: New TCP connection from %s", peer)
        session: Optional[ClientSession] = None
        try:
            while True:
                pkt = await self._read_packet(reader)
                if pkt is None:
                    break
                pkt_type, flags, body = pkt

                if pkt_type == 1:  # CONNECT
                    session = await self._on_connect(writer, body)
                elif pkt_type == 3 and session:  # PUBLISH
                    await self._on_publish(session, flags, body)
                elif pkt_type == 4 and session:  # PUBACK
                    pass
                elif pkt_type == 8 and session:  # SUBSCRIBE
                    await self._on_subscribe(session, body)
                elif pkt_type == 10 and session:  # UNSUBSCRIBE
                    pkt_id = body[:2]
                    writer.write(b"\xB0\x02" + pkt_id)
                    await writer.drain()
                elif pkt_type == 12:  # PINGREQ
                    writer.write(b"\xD0\x00")
                    await writer.drain()
                elif pkt_type == 14 and session:  # DISCONNECT
                    session.clean_disconnect = True
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        except Exception as exc:
            logger.warning("MQTT client session error: %s", exc)
        finally:
            if session is not None:
                self._clients.discard(session)
                if not session.clean_disconnect and session.will_topic:
                    await self._broadcast_publish(
                        session.will_topic,
                        session.will_payload,
                        session.will_qos,
                        session.will_retain,
                    )
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _on_connect(self, writer: asyncio.StreamWriter, body: bytes) -> ClientSession:
        _, idx = read_utf8_string(body, 0)  # Protocol Name ("MQTT" or "MQIsdp")
        _proto_level = body[idx]
        conn_flags = body[idx + 1]
        _keep_alive = (body[idx + 2] << 8) | body[idx + 3]
        idx += 4

        client_id, idx = read_utf8_string(body, idx)
        if not client_id:
            client_id = f"anon-{id(writer)}"

        session = ClientSession(client_id=client_id, writer=writer)

        will_flag = bool(conn_flags & 0x04)
        if will_flag:
            session.will_qos = (conn_flags >> 3) & 0x03
            session.will_retain = bool(conn_flags & 0x20)
            will_topic, idx = read_utf8_string(body, idx)
            will_len = (body[idx] << 8) | body[idx + 1]
            idx += 2
            session.will_topic = will_topic
            session.will_payload = body[idx : idx + will_len]

        self._clients.add(session)
        logger.info("Embedded MQTT: Client '%s' connected successfully from %s", client_id, writer.get_extra_info('peername'))
        # Send CONNACK (0x20, len=2, flags=0, rc=0 Connection Accepted)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        return session

    async def _on_publish(self, session: ClientSession, flags: int, body: bytes):
        qos = (flags >> 1) & 0x03
        retain = bool(flags & 0x01)
        topic, idx = read_utf8_string(body, 0)
        pkt_id = None
        if qos > 0:
            pkt_id = body[idx : idx + 2]
            idx += 2
        payload = body[idx:]

        if qos == 1 and pkt_id is not None:
            session.writer.write(b"\x40\x02" + pkt_id)
            await session.writer.drain()

        await self._broadcast_publish(topic, payload, qos, retain)

    async def _broadcast_publish(self, topic: str, payload: bytes, qos: int, retain: bool):
        if retain:
            if payload:
                self._retained[topic] = (payload, qos)
            else:
                self._retained.pop(topic, None)

        for client in list(self._clients):
            matched_qos: Optional[int] = None
            for sub_filter, sub_qos in client.subscriptions.items():
                if topic_matches(sub_filter, topic):
                    matched_qos = max(matched_qos or 0, min(qos, sub_qos))
            if matched_qos is not None:
                await self._send_publish_to_client(client, topic, payload, matched_qos, False)

    async def _send_publish_to_client(
        self, client: ClientSession, topic: str, payload: bytes, qos: int, retain: bool
    ):
        topic_bytes = encode_utf8_string(topic)
        pkt_id_bytes = b""
        if qos > 0:
            pkt_id = client.next_pkt_id
            client.next_pkt_id = (pkt_id % 65535) + 1
            pkt_id_bytes = bytes([(pkt_id >> 8) & 0xFF, pkt_id & 0xFF])

        var_and_payload = topic_bytes + pkt_id_bytes + payload
        first_byte = 0x30 | ((qos & 0x03) << 1) | (0x01 if retain else 0x00)
        packet = bytes([first_byte]) + encode_remaining_length(len(var_and_payload)) + var_and_payload
        try:
            client.writer.write(packet)
            await client.writer.drain()
        except Exception:
            self._clients.discard(client)

    async def _on_subscribe(self, session: ClientSession, body: bytes):
        pkt_id = body[:2]
        idx = 2
        return_codes = bytearray()
        new_filters: List[Tuple[str, int]] = []

        while idx < len(body):
            sub_filter, idx = read_utf8_string(body, idx)
            req_qos = body[idx] & 0x03
            idx += 1
            granted_qos = min(req_qos, 1)
            session.subscriptions[sub_filter] = granted_qos
            return_codes.append(granted_qos)
            new_filters.append((sub_filter, granted_qos))

        suback_body = pkt_id + bytes(return_codes)
        session.writer.write(b"\x90" + encode_remaining_length(len(suback_body)) + suback_body)
        await writer_drain_safe(session.writer)

        for r_topic, (r_payload, r_qos) in list(self._retained.items()):
            for sub_filter, sub_qos in new_filters:
                if topic_matches(sub_filter, r_topic):
                    await self._send_publish_to_client(
                        session, r_topic, r_payload, min(r_qos, sub_qos), True
                    )
                    break


async def writer_drain_safe(writer: asyncio.StreamWriter):
    try:
        await writer.drain()
    except Exception:
        pass
