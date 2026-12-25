"""Isaac Sim 5.1 (Kit 107) native desktop WebRTC viewport streaming."""
from ipaddress import IPv4Address
import os


EXTENSION = "omni.kit.livestream.webrtc"
DEFAULT_ADDRESS = "10.192.48.203"
DEFAULT_SIGNAL_PORT = 49100
DEFAULT_MEDIA_PORT = 47998


def stream_address(public_ip=None):
    """Validate the advertised endpoint before loading Isaac Sim."""
    address = IPv4Address(public_ip if public_ip is not None else os.getenv("STRETCH_WEBRTC_IP", DEFAULT_ADDRESS))
    if address.is_unspecified:
        raise ValueError("WebRTC requires an IPv4 address reachable from the streaming client")
    return str(address)


def prepare_streaming():
    """Call before importing OmniGibson. Its old browser-streaming extension is absent in Kit 107."""
    os.environ["OMNIGIBSON_HEADLESS"] = "1"
    os.environ.pop("OMNIGIBSON_REMOTE_STREAMING", None)


def enable_streaming(public_ip=None, signal_port=None, media_port=None):
    """Call on the Kit thread after creating the environment and selecting its active viewport."""
    import carb.settings
    import omni.kit.app
    from isaacsim.core.utils.extensions import enable_extension

    public_ip = stream_address(public_ip)
    signal_port = int(signal_port if signal_port is not None else os.getenv("STRETCH_WEBRTC_SIGNAL_PORT", DEFAULT_SIGNAL_PORT))
    media_port = int(media_port if media_port is not None else os.getenv("STRETCH_WEBRTC_MEDIA_PORT", DEFAULT_MEDIA_PORT))
    if not (1 <= signal_port <= 65535 and 1 <= media_port <= 65535):
        raise ValueError("WebRTC ports must be in 1..65535")

    manager = omni.kit.app.get_app().get_extension_manager()
    settings = carb.settings.get_settings()
    settings.set_string("/app/livestream/publicEndpointAddress", public_ip)
    settings.set_int("/app/livestream/port", signal_port)
    settings.set_int("/app/livestream/fixedHostPort", media_port)
    settings.set_int("/app/livestream/publicEndpointPort", media_port)
    settings.set_string("/app/livestream/ipversion", "ipv4")
    settings.set_string("/app/livestream/proto", "websocket")
    settings.set_bool("/app/livestream/allowDynamicResize", False)
    settings.set_bool("/app/livestream/allowResize", False)
    enable_extension(EXTENSION)
    if not manager.is_extension_enabled(EXTENSION):
        raise RuntimeError(f"Kit failed to enable {EXTENSION}")
    return {
        "backend": EXTENSION,
        "extension_id": manager.get_enabled_extension_id(EXTENSION),
        "extension_enabled": True,
        "server": public_ip,
        "signal_port": signal_port,
        "media_port": media_port,
        "signal_transport": "TCP",
        "media_transport": "UDP",
        "client": "Isaac Sim WebRTC Streaming Client",
    }
