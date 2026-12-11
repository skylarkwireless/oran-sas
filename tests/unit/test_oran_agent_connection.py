import asyncio
from datetime import datetime, timezone

import pytest

from oran_sas.gen import messages_pb2 as messages
from oran_sas.gen import oran_messages_pb2 as oran
from oran_sas.server import oran_agent_connection as module


def request():
    return oran.OranRequest(command=oran.GET_GNB_CONFIG)


def respond(connection, outbound):
    connection.recv_response(
        messages.RoutingMsg(
            message_id=outbound.message_id,
            response=messages.ResponseMsg(
                oran_response=oran.OranResponse(success=True)
            ),
        )
    )


def test_reply_after_old_timeout(monkeypatch):
    # Advance the event-loop clock past the former 10/30-second limits.
    async def scenario():
        connection = module.OranAgentConnection()
        connection.set_connected(True)
        task = asyncio.create_task(connection.send_request(request()))
        outbound = await connection.get_next_outbound()
        remaining = (
            outbound.expires_at.ToDatetime(tzinfo=timezone.utc).timestamp()
            - datetime.now(timezone.utc).timestamp()
        )
        assert 1790 < remaining <= 1800
        loop = asyncio.get_running_loop()
        original_time = loop.time
        monkeypatch.setattr(loop, "time", lambda: original_time() + 31)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not task.done()
        respond(connection, outbound)
        assert (await task).success
        assert not connection._pending

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["cancel", "timeout", "disconnect"])
def test_failed_requests_are_not_replayed(monkeypatch, action):
    if action == "timeout":
        monkeypatch.setattr(module, "REQUEST_TIMEOUT_SECONDS", 0.01)

    async def scenario():
        connection = module.OranAgentConnection()
        connection.set_connected(True)
        task = asyncio.create_task(connection.send_request(request()))
        await asyncio.sleep(0)
        if action == "cancel":
            task.cancel()
            expected = asyncio.CancelledError
        elif action == "disconnect":
            connection.set_connected(False)
            expected = ConnectionError
        else:
            expected = TimeoutError
        with pytest.raises(expected):
            await task
        assert not connection._pending
        connection.set_connected(True)
        fresh = asyncio.create_task(connection.send_request(request()))
        outbound = await connection.get_next_outbound()
        assert outbound.message_id in connection._pending
        respond(connection, outbound)
        assert (await fresh).success
        assert connection._outbound_queue.empty()

    asyncio.run(scenario())
