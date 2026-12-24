import ipaddress
import os
import socket
from urllib.parse import urlparse

import requests
from django.http import HttpResponse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsMyOriginOrAdmin
from infra.flags import is_flag_enabled

PROXY_STRICT_VALIDATION_FLAG = "proxy-strict-validation"
DEFAULT_PROXY_ALLOWED_DOMAINS = (
    "i.scdn.co",
    "mosaic.scdn.co",
    "*.scdn.co",
    "*.spotifycdn.com",
)
MAX_CONTENT_BYTES = 10 * 1024 * 1024  # 10 MB


def _get_allowed_domains():
    raw = os.environ.get("PROXY_ALLOWED_DOMAINS", "")
    domains = [d.strip().lower() for d in raw.split(",") if d.strip()]
    return tuple(domains) if domains else DEFAULT_PROXY_ALLOWED_DOMAINS


def _is_host_allowed(hostname: str, allowed_domains: tuple[str, ...]) -> bool:
    host = hostname.lower().rstrip(".")
    for pattern in allowed_domains:
        pattern = pattern.lower().rstrip(".")
        if pattern.startswith("*."):
            suffix = pattern[1:]
            if host.endswith(suffix) and len(host) > len(suffix):
                return True
        elif host == pattern:
            return True
    return False


def _is_public_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def _validate_target_url(target_url: str, allowed_domains: tuple[str, ...]) -> str | None:
    parsed = urlparse(target_url)
    if parsed.scheme.lower() not in ("http", "https"):
        return "Invalid URL scheme"
    if parsed.username or parsed.password:
        return "Credentials in URL are not allowed"
    if not parsed.hostname or not _is_host_allowed(parsed.hostname, allowed_domains):
        return "Target host is not allowed"

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addr_info = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return "Could not resolve target host"

    if not addr_info or any(not _is_public_ip(entry[4][0]) for entry in addr_info):
        return "Target host resolves to a disallowed IP address"

    return None


class ProxyView(APIView):
    permission_classes = [IsMyOriginOrAdmin]

    def get(self, request):
        target_url = request.GET.get("url")
        if not target_url:
            return Response({"error": "Missing 'url' parameter"}, status=status.HTTP_400_BAD_REQUEST)

        if not is_flag_enabled(PROXY_STRICT_VALIDATION_FLAG, default=False):
            return self._get_legacy(target_url)

        return self._get_strict(target_url)

    def _get_legacy(self, target_url: str):
        parsed = urlparse(target_url)
        if parsed.scheme not in ["http", "https"]:
            return Response({"error": "Invalid URL scheme"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            response = requests.get(target_url, stream=True, timeout=10)
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            return HttpResponse(response.content, content_type=content_type, status=response.status_code)
        except requests.exceptions.RequestException as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def _get_strict(self, target_url: str):
        validation_error = _validate_target_url(target_url, _get_allowed_domains())
        if validation_error:
            return Response({"error": validation_error}, status=status.HTTP_403_FORBIDDEN)

        try:
            with requests.get(target_url, stream=True, timeout=10, allow_redirects=False) as response:
                if response.is_redirect:
                    return Response({"error": "Redirects are not allowed"}, status=status.HTTP_403_FORBIDDEN)

                content_type = response.headers.get("Content-Type", "application/octet-stream")
                if 200 <= response.status_code < 300 and not content_type.lower().startswith("image/"):
                    return Response({"error": "Unsupported media type"}, status=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)

                chunks = []
                total_bytes = 0
                for chunk in response.iter_content(chunk_size=65536):
                    if chunk:
                        total_bytes += len(chunk)
                        if total_bytes > MAX_CONTENT_BYTES:
                            return Response({"error": "Target resource is too large"}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
                        chunks.append(chunk)

                return HttpResponse(b"".join(chunks), content_type=content_type, status=response.status_code)
        except requests.exceptions.Timeout:
            return Response({"error": "Upstream request timed out"}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.exceptions.RequestException:
            return Response({"error": "Failed to fetch target resource"}, status=status.HTTP_502_BAD_GATEWAY)
