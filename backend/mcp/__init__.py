"""Model Context Protocol basic-tools client/server support.

Network servers and their annotations are untrusted. Configuration and every
external tool call are disabled until explicit Ultron One policy approval.
"""

from .client import MCPClient
from .protocol import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS
from .server import MCPServer
from .service import MCPService, MCPServiceError

__all__ = [
    "LATEST_PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "MCPClient",
    "MCPServer",
    "MCPService",
    "MCPServiceError",
]
