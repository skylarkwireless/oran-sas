import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import grpc
from google.protobuf.timestamp_pb2 import Timestamp

from oran_sas.gen import messages_pb2, oran_messages_pb2, tower_agent_pb2_grpc
from oran_sas.server.config_manager import get_logger

REQUEST_TIMEOUT_SECONDS = 30 * 60


class OranAgentConnection:
    """Manages the bidirectional gRPC stream to the ORAN Agent.

    Connects as a gRPC client to the ORAN Agent's RoutingService,
    establishing a bidirectional stream via OpenConnection.

    Provides send_request(OranRequest) -> await OranResponse by queuing
    outbound requests and resolving futures when responses arrive.
    """

    def __init__(self, target: str = "localhost:50051"):
        self.logger = get_logger(__name__)
        self._target = target
        self._connected = False
        self._pending: dict[str, asyncio.Future] = {}
        self._outbound_queue: asyncio.Queue[messages_pb2.RoutingMsg] = asyncio.Queue()
        self._connection_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def is_connected(self) -> bool:
        return self._connected

    def set_connected(self, connected: bool):
        self._connected = connected
        if not connected:
            for msg_id, future in self._pending.items():
                if not future.done():
                    future.set_exception(ConnectionError("ORAN Agent disconnected"))
            self._pending.clear()
            while not self._outbound_queue.empty():
                self._outbound_queue.get_nowait()

    async def connect(self):
        """Start the background connection task to the ORAN Agent."""
        if self._connection_task is None:
            self._loop = asyncio.get_running_loop()
            self._connection_task = asyncio.create_task(self._connection_loop())

    async def disconnect(self):
        """Stop the connection to the ORAN Agent."""
        if self._connection_task:
            self._connection_task.cancel()
            try:
                await self._connection_task
            except asyncio.CancelledError:
                pass
            self._connection_task = None
        self.set_connected(False)

    async def _connection_loop(self):
        """Connect to the ORAN Agent with auto-reconnect and exponential backoff."""
        backoff_delay = 0
        num_retries = 0
        base_delay = 0.5
        max_delay = 10

        while True:
            try:
                if backoff_delay > 0:
                    self.logger.info(
                        f"Reconnecting to ORAN Agent in {backoff_delay:.1f}s..."
                    )
                    await asyncio.sleep(backoff_delay)

                async with grpc.aio.insecure_channel(self._target) as channel:
                    stub = tower_agent_pb2_grpc.RoutingServiceStub(channel)
                    conn = stub.OpenConnection(
                        metadata=(("sender-id", "sasdp"),),
                        wait_for_ready=True,
                    )

                    inbound_task = asyncio.create_task(self._handle_inbound(conn))
                    outbound_task = asyncio.create_task(self._handle_outbound(conn))

                    try:
                        done, pending = await asyncio.wait(
                            [inbound_task, outbound_task],
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in done:
                            if task.exception():
                                self.logger.error(
                                    f"Stream task failed: {task.exception()}"
                                )
                    finally:
                        for task in [inbound_task, outbound_task]:
                            if not task.done():
                                task.cancel()
                                try:
                                    await task
                                except (asyncio.CancelledError, Exception):
                                    pass
                        conn.cancel()
                        self.set_connected(False)

            except asyncio.CancelledError:
                self.logger.info("Connection to ORAN Agent cancelled")
                return
            except Exception:
                self.logger.exception(
                    f"Error connecting to ORAN Agent at {self._target}"
                )

            backoff_delay = min(max_delay, base_delay * (2**num_retries))
            num_retries += 1

    async def _handle_outbound(self, conn):
        """Send open_connection, then push queued requests to the ORAN Agent."""
        self.logger.info(f"Sending OpenConnection to ORAN Agent at {self._target}")
        await conn.write(
            messages_pb2.ConnectionCommMsg(
                open_connection=messages_pb2.OpenConnection()
            )
        )

        # Wait for the connected flag to be set by inbound handler
        for _ in range(50):  # 5 second timeout
            if self._connected:
                break
            await asyncio.sleep(0.1)

        if not self._connected:
            raise TimeoutError("ORAN Agent did not confirm connection")

        self.logger.info(f"Connected to ORAN Agent at {self._target}")

        while self._connected:
            routing_msg = await self.get_next_outbound()
            comm_msg = messages_pb2.ConnectionCommMsg(
                message_id=routing_msg.message_id,
                routing_message=routing_msg,
            )
            await conn.write(comm_msg)

    async def _handle_inbound(self, conn):
        """Read responses from the ORAN Agent stream."""
        while True:
            comm_msg = await conn.read()
            if comm_msg is grpc.aio.EOF:
                self.logger.info("inbound: stream ended (EOF)")
                break
            content_type = comm_msg.WhichOneof("content")
            if content_type == "open_connection":
                self.logger.info("ORAN Agent confirmed connection")
                self.set_connected(True)
            elif content_type == "close_connection":
                self.logger.info("ORAN Agent closed connection")
                break
            elif content_type == "routing_message":
                self.recv_response(comm_msg.routing_message)
            else:
                self.logger.warning(f"inbound: unknown content_type={content_type}")

    async def send_request(
        self, oran_request: oran_messages_pb2.OranRequest
    ) -> oran_messages_pb2.OranResponse:
        if not self._connected:
            raise ConnectionError("ORAN Agent is not connected")

        message_id = str(uuid.uuid4())
        expires_at = Timestamp()
        expires_at.FromDatetime(
            datetime.now(timezone.utc) + timedelta(seconds=REQUEST_TIMEOUT_SECONDS)
        )
        routing_msg = messages_pb2.RoutingMsg(
            message_id=message_id,
            to=["oran"],
            sender=["sasdp"],
            request=messages_pb2.RequestMsg(oran_request=oran_request),
            expires_at=expires_at,
        )

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending[message_id] = future

        try:
            self._outbound_queue.put_nowait(routing_msg)
            return await asyncio.wait_for(future, timeout=REQUEST_TIMEOUT_SECONDS)
        finally:
            self._pending.pop(message_id, None)
            if not future.done():
                future.cancel()

    async def get_next_outbound(self) -> messages_pb2.RoutingMsg:
        while True:
            message = await self._outbound_queue.get()
            future = self._pending.get(message.message_id)
            if future is not None and not future.done():
                return message

    def recv_response(self, routing_msg: messages_pb2.RoutingMsg):
        message_id = routing_msg.message_id
        future = self._pending.pop(message_id, None)
        if future is None:
            self.logger.warning(f"No pending request for message_id={message_id}")
            return
        if future.done():
            return

        response_type = routing_msg.response.WhichOneof("content")
        if response_type == "oran_response":
            future.set_result(routing_msg.response.oran_response)
        elif response_type == "response_error":
            future.set_exception(
                RuntimeError(routing_msg.response.response_error.error_message)
            )
        else:
            future.set_exception(
                RuntimeError(f"Unexpected response type: {response_type}")
            )
