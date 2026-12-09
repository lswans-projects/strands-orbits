"""Local evaluation sandbox for repeatable, auditable agent runs.

Not Strands Box and not an isolation boundary; see :mod:`.harness`.
"""

from .harness import (
    SANDBOX_NAME,
    CredentialsInEnvironment,
    LocalEvaluationSandbox,
    NetworkBlocked,
    SandboxConfig,
    SandboxContext,
    SandboxResult,
)
from .scripted_model import ScriptedCall, ScriptedModel
from .transcript import TranscriptTampered, TranscriptWriter, read_transcript

__all__ = [
    "SANDBOX_NAME",
    "CredentialsInEnvironment",
    "LocalEvaluationSandbox",
    "NetworkBlocked",
    "SandboxConfig",
    "SandboxContext",
    "SandboxResult",
    "ScriptedCall",
    "ScriptedModel",
    "TranscriptTampered",
    "TranscriptWriter",
    "read_transcript",
]
