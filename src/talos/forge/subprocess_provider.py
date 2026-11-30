"""The provider contract over the executor. Only trusted code declares what it runs.

The program receives the item contents on standard input, without labels, and nothing else
from the request. Its context entries are untrusted data. No real CLI adapter exists.
"""

import json
from collections.abc import Sequence

from talos.errors import DispatchError
from talos.forge.capacity import CapacityLimiter
from talos.forge.command import CommandSpec
from talos.forge.contract import (
    EventKind,
    EventSink,
    Provider,
    ProviderEvent,
    ProviderFailure,
    ProviderReply,
    ProviderRequest,
    ProviderStatus,
)
from talos.forge.executor import Execution, Executor
from talos.forge.protocol import Ending


def encode_request(request: ProviderRequest) -> bytes:
    body = {
        "instruction": request.instruction.content.decode("utf-8"),
        "context": [item.content.decode("utf-8") for item in request.context],
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class SubprocessProvider:
    def __init__(self, spec: CommandSpec, executor: Executor) -> None:
        self._spec = spec
        self._executor = executor

    @property
    def capacity(self) -> CapacityLimiter:
        """The limiter that holds unconfirmed runs. The dispatcher must use the same one."""
        return self._executor.capacity

    @property
    def destination_id(self) -> str:
        """The destination whose runs are recorded and held. It must match the wiring."""
        return self._spec.destination_id

    async def run(self, request: ProviderRequest, emit: EventSink) -> ProviderReply:
        execution = await self._executor.execute(
            self._spec,
            encode_request(request),
            request.max_output_bytes,
            lambda size: emit(ProviderEvent(EventKind.OUTPUT, size)),
        )
        return self._reply(execution)

    def _reply(self, execution: Execution) -> ProviderReply:
        if not execution.cleanup_confirmed:
            raise ProviderFailure(ProviderStatus.PROVIDER_ERROR)
        if execution.output_exceeded:
            raise ProviderFailure(ProviderStatus.MALFORMED_RESPONSE)
        if execution.ending in (Ending.START_FAILED, Ending.NOT_STARTED):
            raise ProviderFailure(ProviderStatus.UNAVAILABLE)
        if execution.ending is not Ending.EXITED or execution.exit_code is None:
            raise ProviderFailure(ProviderStatus.PROVIDER_ERROR)
        if execution.exit_code != 0:
            meanings = dict(self._spec.exit_statuses)
            raise ProviderFailure(meanings.get(execution.exit_code, ProviderStatus.PROVIDER_ERROR))
        try:
            return ProviderReply(execution.output.decode("utf-8"))
        except UnicodeDecodeError:
            # Suppress the cause: it quotes the output.
            raise ProviderFailure(ProviderStatus.MALFORMED_RESPONSE) from None


def build_providers(specs: Sequence[CommandSpec], executor: Executor) -> dict[str, Provider]:
    """Bind each specification to its own destination."""
    providers: dict[str, Provider] = {}
    for spec in specs:
        if spec.destination_id in providers:
            raise DispatchError("a destination has more than one command")
        providers[spec.destination_id] = SubprocessProvider(spec, executor)
    return providers
