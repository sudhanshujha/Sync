"""The target interfaces every adapter implements. No OS code and no network code lives here."""

from .ports import MediaSink, MediaSource, OutputControl, Transform, Transport
from .registry import AdapterRegistry, Unavailable
from .types import AUDIO, FILE, INFO, INPUT, TEXT, VIDEO, Frame, MediaFormat

__all__ = ["AUDIO", "FILE", "INFO", "INPUT", "TEXT", "VIDEO", "Frame", "MediaFormat", "MediaSource",
           "MediaSink", "Transform", "Transport", "OutputControl", "AdapterRegistry", "Unavailable"]
