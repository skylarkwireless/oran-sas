#!/usr/bin/env python3

import argparse
import asyncio
import os
from pathlib import Path

import grpc
import uvloop
import yaml

from oran_sas.gen import messages_pb2, tower_agent_pb2_grpc
from oran_sas.server.config_manager import configure_logging, get_logger
from oran_sas.server.grpc_handler import SASMessageHandler


class RoutingServiceServicer(tower_agent_pb2_grpc.RoutingServiceServicer):
    """gRPC RoutingService implementation that dispatches RoutingMsg to SASMessageHandler."""

    def __init__(self, handler: SASMessageHandler):
        self.handler = handler
        self.logger = get_logger(__name__)

    async def OpenConnection(self, request_iterator, context):
        """Bidirectional streaming: receive ConnectionCommMsg, yield ConnectionCommMsg.

        Handles CLI client connections. The ORAN Agent connection is managed
        separately by OranAgentConnection (client mode to port 50051).
        """
        oran_conn = getattr(self.handler, "oran_connection", None)

        async for conn_msg in request_iterator:
            content_type = conn_msg.WhichOneof("content")
            if content_type == "routing_message":
                routing_msg = conn_msg.routing_message
                msg_type = routing_msg.WhichOneof("payload")

                if msg_type == "request":
                    request_type = routing_msg.request.WhichOneof("content")
                    if request_type == "sas_request":
                        cmd = routing_msg.request.sas_request.command
                        try:
                            loop = asyncio.get_running_loop()
                            response_payload = await loop.run_in_executor(
                                None, self.handler.handle_message, routing_msg
                            )
                        except Exception as e:
                            self.logger.error(
                                f"Error handling SAS command {cmd}: {e}", exc_info=True
                            )
                            response_payload = messages_pb2.ResponseMsg(
                                response_error=messages_pb2.ResponseError(
                                    error_message=str(e)
                                )
                            )
                        response_routing = messages_pb2.RoutingMsg(
                            to=list(reversed(routing_msg.sender)),
                            sender=["sasdp"],
                            message_id=routing_msg.message_id,
                            response=response_payload,
                        )
                        response_routing.expires_at.CopyFrom(routing_msg.expires_at)
                        yield messages_pb2.ConnectionCommMsg(
                            message_id=routing_msg.message_id,
                            routing_message=response_routing,
                        )
                    else:
                        self.logger.warning(f"Unsupported request type: {request_type}")

                elif msg_type == "response":
                    # ORAN Agent sending back a response to our request
                    if oran_conn:
                        oran_conn.recv_response(routing_msg)

            elif content_type == "open_connection":
                self.logger.info("CLI client opened connection")
                yield messages_pb2.ConnectionCommMsg(
                    open_connection=messages_pb2.OpenConnection()
                )

            elif content_type == "close_connection":
                self.logger.info("CLI client closed connection")
                break


def load_server_credentials(config_path: str) -> grpc.ServerCredentials:
    config_path_obj = Path(config_path).expanduser()
    with config_path_obj.open() as f:
        config = yaml.safe_load(f)

    certs = config.get("certificates", {})

    default_cert_paths = [
        Path("/etc/ssl/certs/client-chain.pem"),
        Path.home() / "certs" / "client-chain.pem",
    ]
    default_key_paths = [
        Path("/etc/ssl/private/client.key"),
        Path.home() / "certs" / "client.key",
    ]

    # Older configs shared the server_cert bundle between SAS and gRPC.
    if cert_path_str := certs.get("grpc_server_cert") or certs.get("server_cert"):
        server_cert_path = Path(cert_path_str).expanduser()
    else:
        server_cert_path = next(
            (p for p in default_cert_paths if p.exists()), default_cert_paths[1]
        )

    if key_path_str := certs.get("server_key"):
        server_key_path = Path(key_path_str).expanduser()
    else:
        server_key_path = next(
            (p for p in default_key_paths if p.exists()), default_key_paths[1]
        )

    server_cert = server_cert_path.read_bytes()
    server_key = server_key_path.read_bytes()

    return grpc.ssl_server_credentials(
        [(server_key, server_cert)],
        root_certificates=server_cert,
        require_client_auth=False,
    )


async def serve(args, logger):
    """Async server function using grpc.aio"""
    from oran_sas.server.oran_agent_connection import OranAgentConnection

    server = grpc.aio.server()
    oran_connection = (
        OranAgentConnection(target=args.oran_target)
        if args.hw_version == "v3"
        else None
    )

    # Connect to ORAN Agent before handler init (handler discovers devices during init)
    if oran_connection:
        await oran_connection.connect()
        logger.info("Waiting for ORAN Agent connection...")
        for _ in range(100):  # 10 second timeout
            if oran_connection.is_connected():
                break
            await asyncio.sleep(0.1)
        if oran_connection.is_connected():
            logger.info("ORAN Agent connected")
        else:
            logger.warning("ORAN Agent not connected yet, continuing startup...")

    # Run handler init in a thread so V3Hardware._send() can use
    # run_coroutine_threadsafe without blocking the event loop.
    loop = asyncio.get_running_loop()
    handler = await loop.run_in_executor(
        None,
        lambda: SASMessageHandler(
            config=args.config,
            hw_version=args.hw_version,
            sim_config=args.sim_config,
            oran_connection=oran_connection,
        ),
    )
    servicer = RoutingServiceServicer(handler)
    tower_agent_pb2_grpc.add_RoutingServiceServicer_to_server(servicer, server)

    if args.secure:
        server_credentials = load_server_credentials(args.config)
        server.add_secure_port(f"[::]:{args.port}", server_credentials)
        logger.info("Starting gRPC server with TLS enabled")
    else:
        server.add_insecure_port(f"[::]:{args.port}")
        logger.info("Starting gRPC server (insecure mode for internal communication)")

    logger.info(f"Starting SAS Manager server on port {args.port}")
    await server.start()
    logger.info("SAS Manager server started successfully")

    if not args.no_auto_loop:
        await handler.start_auto_loop()

    try:
        await server.wait_for_termination()
    finally:
        logger.info("Shutting down server...")
        if oran_connection:
            await oran_connection.disconnect()
        await server.stop(grace=5)
        logger.info("Server stopped")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-c",
        "--config",
        default="~/sas_config.yaml",
        type=str,
        help="The SAS configuration yaml to apply to this system",
    )
    parser.add_argument(
        "-d",
        "--debug",
        action="store_true",
        help="Start SAS manager with debug prints",
    )

    def _default_port() -> int:
        """Parse port from GRPCADDRESS env var (e.g. '[::]:50053'), else 50053."""
        addr = os.environ.get("GRPCADDRESS", "")
        if ":" in addr:
            try:
                return int(addr.rsplit(":", 1)[1])
            except ValueError:
                pass
        return 50053

    parser.add_argument(
        "-p",
        "--port",
        default=_default_port(),
        type=int,
        help="Port to run gRPC server on (default: from GRPCADDRESS env or 50053)",
    )
    parser.add_argument(
        "--secure",
        action="store_true",
        help="Enable TLS with certificates (default: insecure for internal communication)",
    )
    parser.add_argument(
        "--hw-version",
        default="v3",
        choices=["v3", "v3sim"],
        help="Hardware version: v3 (O-RAN Agent) or v3sim (simulator) [default: v3]",
    )
    parser.add_argument(
        "--json-logs",
        action="store_true",
        help="Output logs in JSON format (default: console format)",
    )
    parser.add_argument(
        "--sim-config",
        default=None,
        type=str,
        help="Device inventory YAML for --hw-version v3sim (e.g., config/device_sim_v3.yaml)",
    )
    parser.add_argument(
        "--no-auto-loop",
        action="store_true",
        help="Disable the automatic protocol cycle loop (for Winnforum test)",
    )
    parser.add_argument(
        "--oran-target",
        default="localhost:50051",
        type=str,
        help="gRPC target for the ORAN Agent (default: localhost:50051)",
    )
    args = parser.parse_args(argv)

    configure_logging(
        level="DEBUG" if args.debug else "INFO",
        json_logs=args.json_logs,
    )

    logger = get_logger(__name__)

    try:
        uvloop.run(serve(args, logger))
    except KeyboardInterrupt:
        logger.info("Server shutdown complete")


if __name__ == "__main__":
    main()
