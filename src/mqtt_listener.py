"""PSK Reporter MQTT listener for DX Spotter.

Manages a single Paho MQTT connection to the PSK Reporter broker, parses
incoming JSON payloads, and forwards raw spot dicts to a caller-supplied
callback.

The caller is responsible for building the subscription topic and establishing
raw payloads (DXCC lookup, distance computation, etc.) before passing them to
the Qt spot table.

Example usage::

    listener = MqttListener(
        host='mqtt.pskreporter.info',
        port=1883,
        topic='pskr/filter/v2/20m/FT8/+/+/+/+/+/+/#',
        on_spot=my_callback,
    )
    listener.start()
    # … later …
    listener.stop()
"""

from __future__ import annotations

import json
import time
import traceback
from collections.abc import Callable

import paho.mqtt.client as mqtt

import connection_log

# Source name in the Logging Connections window
_LOG_SOURCE: str = "PSKR"

import error_log

# Callable receiving a raw PSK Reporter JSON payload dict.
SpotCallback = Callable[[dict], None]

# Seconds between reconnection attempts after the connection is lost (or the
# first connection fails).  Kept long so the broker is not hammered.
RECONNECT_DELAY_S: int = 300


class MqttListener:
    """Manages a Paho MQTT connection to the PSK Reporter broker.

    Connects to the broker, subscribes to a topic, parses incoming JSON
    payloads, and forwards raw spot dicts to ``on_spot``.  Connection state
    is available via the :attr:`connected` property and is polled by the
    caller (rather than pushed via callbacks) to keep the interface simple.

    One connection is opened by :meth:`start`.  If it is lost, or the first
    attempt fails, Paho tries again every :data:`RECONNECT_DELAY_S` seconds
    (5 minutes).  If the broker refuses the connection, no further attempts
    are made and :attr:`refused_reason` is set, so the GUI can tell the user.

    Parameters
    ----------
    host : str
        MQTT broker hostname or IP address.
    port : int
        MQTT broker TCP port (PSK Reporter uses ``1883``).
    topic : str
        Initial subscription topic string.
    on_spot : SpotCallback
        Called for each successfully parsed JSON payload.  Receives the raw
        dict directly from ``json.loads`` — no filtering or enrichment applied.
        Invoked from the Paho network thread; implementations must be
        thread-safe (use Qt signals, not direct widget updates).
    """

    def __init__(
        self,
        host: str,
        port: int,
        topic: str,
        on_spot: SpotCallback,
    ) -> None:
        """Initialize the listener without connecting.

        Parameters
        ----------
        host : str
            MQTT broker hostname.
        port : int
            MQTT broker port.
        topic : str
            Subscription topic used on first connect.
        on_spot : SpotCallback
            Callback invoked for each parsed spot payload dict.
        """
        self._host = host
        self._port = port
        self._topic = topic
        self._on_spot = on_spot
        self._connected: bool = False
        self._last_message_time: float = 0.0
        self._refused_reason: str = ""

        self._client: mqtt.Client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.reconnect_delay_set(RECONNECT_DELAY_S, RECONNECT_DELAY_S)
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message
        self._client.on_log = self._handle_log

    # -- public interface -----------------------------------------------------

    @property
    def connected(self) -> bool:
        """``True`` when the broker connection is currently established."""
        return self._connected

    @property
    def refused_reason(self) -> str:
        """Broker's reason for refusing the connection; empty if not refused."""
        return self._refused_reason

    @property
    def host(self) -> str:
        """MQTT broker hostname."""
        return self._host

    @property
    def port(self) -> int:
        """MQTT broker TCP port."""
        return self._port

    @property
    def topic(self) -> str:
        """The active subscription topic string."""
        return self._topic

    @property
    def last_message_time(self) -> float:
        """Unix timestamp of the most recent message from the broker, or 0.0.

        Updated on every incoming message before JSON parsing, so it reflects
        broker activity even for payloads that fail to decode.
        """
        return self._last_message_time

    def start(self) -> None:
        """Connect to the broker and start the background network loop.

        Returns immediately; the Paho ``loop_start()`` thread handles I/O,
        including the first connection (so a missing network is retried, not
        raised).  The :attr:`connected` property transitions to ``True`` once
        the broker acknowledges the connection (asynchronously).
        """
        print(f"MQTT: connecting to {self._host}:{self._port}")
        connection_log.log(
            _LOG_SOURCE,
            connection_log.EVENT,
            f"connecting to {self._host}:{self._port}",
        )
        self._client.connect_async(self._host, self._port, keepalive=60)
        self._client.loop_start()

    def stop(self) -> None:
        """Disconnect cleanly from the broker and stop the network loop.

        Blocks until the network thread has sent the MQTT ``DISCONNECT`` and
        exited (at most about a second while waiting to reconnect).
        """
        self._client.disconnect()
        self._client.loop_stop()

    def resubscribe(self, new_topic: str) -> None:
        """Switch the active subscription to a new topic.

        Unsubscribes from the current topic (if any), stores the new topic,
        and subscribes.  Safe to call with the same topic string to force a
        clean resubscription (e.g., after a restart).

        Parameters
        ----------
        new_topic : str
            Replacement subscription topic.
        """
        if self._topic:
            self._client.unsubscribe(self._topic)
        self._topic = new_topic
        self._client.subscribe(self._topic)
        print(f"MQTT: subscribed to {self._topic}")

    # -- paho callbacks (network thread) --------------------------------------

    def _handle_connect(self, client, userdata, flags, rc, properties) -> None:
        # Fired by paho when the broker answers a connection attempt.  A
        # refusal stops the network loop: do not retry until the user asks.
        if rc.is_failure:
            self._refused_reason = str(rc)
            print(f"MQTT: connection refused ({rc}); not reconnecting")
            client.disconnect()
            return
        self._connected = True
        print(f"MQTT: connected (rc={rc}), subscribing to {self._topic}")
        client.subscribe(self._topic)

    def _handle_disconnect(self, client, userdata, flags, rc, properties) -> None:
        # Fired by paho on clean or unclean disconnect.
        self._connected = False
        print(f"MQTT: disconnected (rc={rc})")
        connection_log.log(_LOG_SOURCE, connection_log.EVENT, f"disconnected ({rc})")

    def _handle_log(self, client, userdata, level, buf: str) -> None:
        # Paho's protocol log ("Sending CONNECT", "Received CONNACK", ...) for
        # the Logging Connections window.  Sent packets and events are always
        # logged (connection_log keeps them as history); received PUBLISH
        # packets are logged with their payload by _handle_message instead.
        if buf.startswith("Sending "):
            connection_log.log(_LOG_SOURCE, connection_log.SENT, buf[8:])
        elif buf.startswith("Received "):
            if not buf.startswith("Received PUBLISH"):
                connection_log.log(_LOG_SOURCE, connection_log.RECEIVED, buf[9:])
        else:
            connection_log.log(_LOG_SOURCE, connection_log.EVENT, buf)
        if rc.is_failure:
            error_log.log_event(f"MQTT: disconnected (rc={rc})")

    def _handle_message(self, client, userdata, msg) -> None:
        # Parse incoming JSON and forward raw payload to the caller's callback.
        self._last_message_time = time.time()  # stamp before parsing
        if connection_log.is_logging(_LOG_SOURCE):
            connection_log.log(
                _LOG_SOURCE,
                connection_log.RECEIVED,
                f"PUBLISH {msg.topic} {msg.payload.decode('utf-8', errors='replace')}",
            )
        try:
            payload = json.loads(msg.payload)
        except json.JSONDecodeError as exc:
            print(f"MQTT: JSON decode error: {exc}")
            return
        # paho re-raises a callback exception out of its network thread,
        # which ends the thread: the feed stops for good while ``connected``
        # stays True.  Report the bad payload and keep the thread alive.
        try:
            self._on_spot(payload)
        except Exception:  # noqa: BLE001 - any exception ends paho's thread
            print(f"MQTT: error handling payload {payload!r}")
            traceback.print_exc()
            error_log.log_exception(f"MQTT: error handling payload {payload!r}")
