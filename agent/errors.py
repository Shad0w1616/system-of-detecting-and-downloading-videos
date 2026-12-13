"""Stable diagnostics without exception messages, URLs, tokens or local paths."""
import errno
import socket
import ssl
from urllib.error import URLError


def io_error_code(exc):
    network = isinstance(exc, URLError)
    for _ in range(4):
        if isinstance(exc, URLError) and isinstance(exc.reason, BaseException):
            exc = exc.reason
        else:
            break
    if isinstance(exc, socket.gaierror):
        return 'DNS_RESOLUTION_FAILED'
    if isinstance(exc, ssl.SSLCertVerificationError):
        return 'TLS_CERTIFICATE_ERROR'
    if isinstance(exc, ssl.SSLError):
        return 'TLS_CONNECTION_ERROR'
    if isinstance(exc, TimeoutError):
        return 'NETWORK_TIMEOUT'
    code = getattr(exc, 'errno', None)
    if code in (errno.ENOSPC, errno.EDQUOT):
        return 'STORAGE_FULL'
    if code in (errno.EACCES, errno.EPERM):
        return 'STORAGE_PERMISSION_DENIED'
    if code == errno.EROFS:
        return 'STORAGE_READ_ONLY'
    if code in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return 'NETWORK_UNREACHABLE'
    if code == errno.ECONNREFUSED:
        return 'CONNECTION_REFUSED'
    if code in (errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE):
        return 'CONNECTION_INTERRUPTED'
    return 'NETWORK_ERROR' if network else 'IO_ERROR'
