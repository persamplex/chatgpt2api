"""CDP Driver — browser automation via Chrome DevTools Protocol.

Connects to an existing Chrome instance via CDP websocket.
Provides typed primitives for:
  - Auth token management
  - JS evaluation
  - Page navigation
  - Message input via CDP Input.insertText
  - Response retrieval via conversation API
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace

from .selectors import visible_editor
from .breakers import BreakerKind, BreakerRegistry
from .diagnostics import diagnose
from .lock_resolver import OwnedTabRequiredError

try:
    import websockets
except ImportError:
    raise ImportError("pip install websockets")

logger = logging.getLogger(__name__)


@dataclass
class StreamChunk:
    """A single streaming chunk."""

    delta: str
    finish_reason: str | None = None


# Conservative fallback wait (seconds) when ChatGPT's pop-up gives no exact
# number (it usually says "a few minutes"). Chosen to be long enough to let
# a real cooldown clear but short enough that a transient blip recovers fast.
RATE_LIMIT_DEFAULT_RETRY_AFTER = 60

# Re-exported from backend_client (Phase 5 PR1 extraction) for back-compat.
# Canonical home is now backend_client.py.
from .backend_client import TOKEN_TTL_SECONDS  # noqa: E402,F401

# Phase 5 PR4: generation-completion stall window + rate-limit pop-up text
# matcher extracted into completion_detector.py; re-exported here for back-compat
# (is_rate_limited_text is imported from cdp_driver by api_server, chatgpt_dom,
# and tests). _RATE_LIMIT_PHRASES stays private to completion_detector.
from .completion_detector import (  # noqa: E402,F401
    PHASE_STALL_SECONDS,
    is_rate_limited_text,
)

# How long to wait (seconds) for a freshly-created owned tab to settle on
# chatgpt.com before refreshing the access token. ``_create_owned_tab`` only
# waits for the target's webSocketDebuggerUrl to appear in /json/list, which
# fires within milliseconds of Target.createTarget — well before the page has
# navigated to chatgpt.com. Calling ``_refresh_token`` on that cold tab races:
# the relative ``fetch('/api/auth/session')`` resolves against the wrong origin
# (e.g. about:blank) and returns an empty accessToken, tripping the auth gate
# and killing the whole MCP process on startup. Polling for readiness first
# (page on chatgpt.com + readyState !== 'loading') lets the fetch resolve
# correctly. 10s is generous for even a slow first load; the 0.5s poll cadence
# matches ``navigate_new_chat``.
_CONNECT_READY_TIMEOUT = 10

# ChatGPT composer / send-button selectors.
#
# Canonical home moved to chatgpt_dom.py in Phase 5 PR3; re-exported here for
# back-compat (tests import these from cdp_driver, and the navigation methods
# that stay here still reference them).
from .chatgpt_dom import (  # noqa: E402,F401
    COMPOSER_FALLBACK_SELECTOR,
    COMPOSER_SELECTOR,
    SEND_BUTTON_FALLBACK_SELECTOR,
    SEND_BUTTON_SELECTOR,
)

# ── P2: Navigation readiness probe ────────────────────────────────────────
#
# Co-designed with ChatGPT (vision-alignment cycle, conversation 6a4ebb2a).
# Replaces the opaque "ready composer" poll with a staged probe that captures
# WHICH readiness stage passed and which failed. When the poll fails, the
# error message names the stage (e.g. "url correct but composer not present")
# instead of the old "did not reach a ready composer within the timeout".
#
# Stages (each must pass for the next to matter):
#   url_correct → document_ready → app_shell_present → composer_present

@dataclass
class NavigationReadinessProbe:
    """Results of a single navigation-readiness probe poll.

    Captured each poll iteration so the caller can build a diagnostic error
    message naming the stage that failed. The JS probe evaluates all stages
    in one ``Runtime.evaluate`` call (no extra round-trips).
    """
    url: str
    ready_state: str
    app_shell_present: bool
    composer_present: bool

    @property
    def document_ready(self) -> bool:
        return self.ready_state == "complete"

    def is_ready(self, url_correct: bool) -> bool:
        """All stages passed — page loaded AND composer ready AND URL matches.

        ``url_correct`` is passed by the caller (it knows the target
        conversation_id; the probe doesn't).
        """
        return (
            url_correct
            and self.document_ready
            and self.app_shell_present
            and self.composer_present
        )

    def diagnostic_summary(self, url_correct: bool) -> str:
        """Human-readable description of which stage failed.

        Names the first failing stage so the error message points at the
        real problem instead of an opaque 'timeout'.
        """
        if not url_correct:
            return f"url displaced (got {self.url[:80]})"
        if not self.document_ready:
            return f"document still loading (readyState={self.ready_state})"
        if not self.app_shell_present:
            return "app shell not present (ChatGPT nav/sidebar missing)"
        if not self.composer_present:
            return "composer not present (selector did not match after page loaded)"
        return "all stages passed"


class RateLimitError(RuntimeError):
    """Raised when ChatGPT shows its 'Too many requests' rate-limit pop-up.

    Carries ``retry_after`` (seconds) so consumer layers can surface a
    standard OpenAI 429 with a ``Retry-After`` header, or an MCP structured
    result with a machine-readable wait. When the pop-up text is available,
    construct via :meth:`from_text` to parse the duration automatically.

    ChatGPT temporarily throttles rapid conversation access. When this fires
    the assistant never responds, so without detection ``send_and_stream``
    would spin for 60s and time out. Catching the pop-up lets callers fail
    fast with a clear, actionable message.
    """

    def __init__(
        self,
        message: str | None = None,
        retry_after: int = RATE_LIMIT_DEFAULT_RETRY_AFTER,
    ) -> None:
        if message is None:
            message = f"ChatGPT rate limit reached (Too many requests). Retry in {retry_after}s."
        super().__init__(message)
        self.retry_after = int(retry_after)

    @classmethod
    def from_text(cls, text: str) -> RateLimitError:
        """Build a RateLimitError, parsing the wait from the pop-up *text*."""
        retry_after = parse_retry_after(text)
        return cls(retry_after=retry_after)


class AuthExpiredError(RuntimeError):
    """Raised when the ChatGPT access token is stale or rejected (HTTP 401).

    Previously a 401 from /backend-api/* was silently swallowed (reads
    returned []/{}/'', send_and_stream blocked 60s then raised a generic
    "Timed out waiting for assistant response"). This error surfaces the
    real cause so callers can prompt re-login instead of misdiagnosing it
    as a timeout or empty data.
    """

    def __init__(self, message: str | None = None) -> None:
        if message is None:
            message = "ChatGPT session expired — re-login required"
        super().__init__(message)


class GenerationStuckError(RuntimeError):
    """Raised when a generation stalls — no DOM progress within the stall window.

    Distinct from a *slow* generation (which keeps making progress and is
    allowed the full timeout). The ``phase`` and ``stalled_for_s`` attributes
    are machine-readable so MCP/REST layers can surface them in structured
    results; the message is for humans.

    - ``phase == "phase_1_appear"``: assistant message node never appeared.
    - ``phase == "phase_2_stream"``: streaming started but text stopped changing.

    P1 (2026-07-08): phase-2 stalls now carry richer structured fields for
    observability and caller-side reconciliation decisions:

    - ``stall_kind``: ``"first_content_timeout"`` (no text appeared within the
      first-content budget — common for reasoning models in the thinking phase)
      or ``"stream_idle_timeout"`` (text appeared then stopped progressing) or
      ``"hard_timeout"`` (absolute wall-clock cap exceeded).
    - ``model_class``: ``"reasoning"`` or ``"default"`` (from classify_model).
    - ``elapsed_seconds``: total time spent in phase-2 observation.
    - ``generation_active_signal``: whether a DOM thinking/generating indicator
      was present at the moment of the stall (advisory — a liveness hint).
    - ``turn_id``: the turn anchor's captured UUID if available, for caller-side
      reconciliation/retry of OBSERVATION (never retry the send).

    The structured fields are optional (keyword-only) so existing phase-1
    construction sites remain compatible. Callers should NEVER auto-retry the
    SEND on a phase-2 stall (the generation may still be running and would
    duplicate the message). Safe retry is observation-only: re-read the
    conversation and reconcile against the same turn.
    """

    def __init__(
        self,
        phase: str,
        stalled_for_s: float,
        *,
        stall_kind: str | None = None,
        model_class: str | None = None,
        elapsed_seconds: float | None = None,
        generation_active_signal: bool | None = None,
        turn_id: str | None = None,
    ) -> None:
        self.phase = phase
        self.stalled_for_s = float(stalled_for_s)
        # P1 structured fields (optional for back-compat with phase-1 sites).
        self.stall_kind = stall_kind
        self.model_class = model_class
        self.elapsed_seconds = float(elapsed_seconds) if elapsed_seconds is not None else None
        self.generation_active_signal = generation_active_signal
        self.turn_id = turn_id
        # Human-readable message includes the stall kind if available.
        kind_str = f" ({stall_kind})" if stall_kind else ""
        super().__init__(
            f"Generation stalled in {phase}{kind_str} for {stalled_for_s:.0f}s — no DOM progress"
        )


class CDPJSError(RuntimeError):
    """Raised by _js_strict when a JS evaluation fails (exceptionDetails or
    CDP-level error). The soft _js collapses these to "" silently; _js_strict
    surfaces them so callers can distinguish "the JS threw" from "the result
    is genuinely empty." Carries the raw exceptionDetails for diagnosis.
    """

    def __init__(self, message: str, details: dict | None = None) -> None:
        self.details = details or {}
        super().__init__(message)


class SendReadinessError(RuntimeError):
    """Raised when the composer / send-readiness path fails — no composer found,
    the composer wouldn't focus, or the send button didn't fire.

    Typed (not bare ``RuntimeError``) so the breaker wiring can classify it
    explicitly at the catch site as ``BreakerKind.COMPOSER_SEND_READINESS``
    rather than guessing from a string. Raised by ``_ensure_send_ready``,
    ``type_message``, and ``click_send``.
    """


class CDPReconnectError(RuntimeError):
    """Raised when CDP reconnect exhausts its 3-attempt backoff without
    re-establishing the websocket.

    Typed (not bare ``RuntimeError``) so the breaker wiring can classify it
    explicitly as ``BreakerKind.CDP_RECONNECT``.
    """


# Phrases ChatGPT uses in its rate-limit pop-up + the ``is_rate_limited_text``
# matcher moved to completion_detector.py (Phase 5 PR4); re-exported above.

def parse_retry_after(text: str, default: int = RATE_LIMIT_DEFAULT_RETRY_AFTER) -> int:
    """Extract a retry-after duration in seconds from ChatGPT's pop-up text.

    The pop-up usually says "Please wait a few minutes" with no exact number;
    in that case we return *default*. When an explicit number is present
    ("try again in 2 minutes", "wait 30 seconds"), parse and convert it.

    Words like "a few minutes" are deliberately NOT parsed to a specific value
    (they're vague); the conservative default is safer than guessing.
    """
    if not text:
        return default
    lowered = text.lower()

    # Look for "<n> minute(s)" or "<n> min", "<n> second(s)" / "<n> sec(s)".
    # Match digits or number words.
    _NUM_WORDS = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }

    def _to_num(token: str) -> int | None:
        if token.isdigit():
            return int(token)
        return _NUM_WORDS.get(token)

    # "<n> minute(s)" → seconds = n * 60
    m = re.search(
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:minutes?|mins?)", lowered
    )
    if m:
        n = _to_num(m.group(1))
        if n is not None:
            return n * 60

    # "<n> second(s)" / "<n> sec(s)"
    m = re.search(
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:seconds?|secs?)", lowered
    )
    if m:
        n = _to_num(m.group(1))
        if n is not None:
            return n

    return default


class CDPDriver:
    """Chrome DevTools Protocol driver for ChatGPT automation."""

    def __init__(
        self,
        cdp_port: int = 9222,
        tab_mode: str = "owned",
        instance_id: str | None = None,
        breakers: BreakerRegistry | None = None,
        *,
        parallel_tabs: bool = False,
        existing_target: str | None = None,
    ) -> None:
        self.port = cdp_port
        # PR4/5: when True, owned-tab creation is mandatory (no shared-tab
        # fallback) and the resolver grants per-target locks. Config validates
        # tab_mode=owned when this is True; here we just store the flag.
        self._parallel_tabs = parallel_tabs
        # Tab isolation strategy: "owned" creates a dedicated chatgpt.com tab
        # per driver (multi-session safe — two drivers get two DOMs). "adopt"
        # reuses an existing chatgpt.com tab (single-process compat). The
        # default is "owned" because adoption lets one session navigate
        # another's shared tab out from under it. See connect().
        self.tab_mode = tab_mode if tab_mode in ("owned", "adopt") else "owned"
        # Owned-tab registry (R3): persists this instance's owned tab so a
        # restarted process reclaims its OWN prior tab instead of orphaning it
        # and creating a new one. Reclaim is instance-scoped (never cross-
        # session adoption) and lease-protected (never steals a live owner's
        # tab). None disables the registry (e.g. adopt mode, tests).
        from .tab_registry import TabRegistry

        self.instance_id = instance_id or TabRegistry.derive_instance_id(cdp_port=cdp_port)
        self._tab_registry = TabRegistry(self.instance_id) if tab_mode == "owned" else None
        self._heartbeat_task: asyncio.Task | None = None
        self._ws = None
        self._msg_id = 0
        self._access_token = ""
        self._user_name = ""
        self._token_fetched_at: float = 0.0
        # Observability for refresh attempts distinct from the last *accepted*
        # token time. _token_fetched_at advances only on a non-empty token;
        # _last_refresh_attempt_at advances on every fetch attempt (success
        # or fail), so backoff/diagnostics can distinguish "stale token, last
        # refresh tried Ns ago" from "never refreshed."
        self._last_refresh_attempt_at: float = 0.0
        self._current_conv_id: str | None = None
        self._current_model: str | None = None
        # CDP response routing (#7): id-keyed futures + background reader
        self._pending: dict[int, asyncio.Future] = {}
        self._reader_task: asyncio.Task | None = None
        # A2: unsolicited CDP event dispatch table. The reader loop consults
        # this for events without an id (Network.requestWillBeSent, etc.).
        # Handlers must be fast and non-blocking — the reader loop is the sole
        # ws.recv() consumer and resolves all pending command futures; heavy
        # work must be scheduled via loop.create_task. See CDPTransport._reader_loop.
        self._cdp_event_handlers: dict[str, callable] = {}
        # A2: identity listener (network-event-driven UUID capture). Owned by
        # the driver (Layer 2), attached on connect/reconnect. Lazy-imported
        # at attach time to avoid a module-load circular dependency.
        self._identity_listener = None
        # Tab isolation: the targetId of the tab this driver is attached to.
        # _owns_target records whether *we* created it: only tabs we created are
        # closed in close(), so a driver that adopted an existing tab (e.g.
        # Chrome's launch tab) never closes a tab it didn't open — preventing
        # tab accumulation across service restarts while preserving the user's
        # open tabs on clean shutdown.
        self._target_id: str | None = existing_target
        self._existing_target = existing_target
        self._owns_target: bool = False
        # Phase 4 PR2: optional circuit-breaker registry. When set, failure
        # sites record/trip their kind and success sites clear failures /
        # recover half-open breakers. None = back-compat (tests, legacy
        # construction) — every recorder checks `if self._breakers:`.
        self._breakers = breakers
        # Phase 5 PR1: backend-api fetch helpers extracted into BackendClient.
        # Lazy import (like _tab_registry) to avoid load-time coupling; the
        # client holds a back-reference to this driver for transport + state.
        from .backend_client import BackendClient

        self._backend_client = BackendClient(self)
        # Phase 5 PR2: CDP wire primitives extracted into CDPTransport. Lazy
        # import for the same reason; the transport reaches through this driver
        # for _ws/_msg_id/_pending and calls back into reconnect() on socket death.
        from .cdp_transport import CDPTransport

        self._transport = CDPTransport(self)
        # Phase 5 PR3: ChatGPT composer DOM interaction extracted into
        # ChatGPTDom. Lazy import for the same reason; the DOM layer reaches
        # through this driver for _js/_cdp/_breakers and calls back into
        # navigate_new_chat() for the send-readiness path.
        from .chatgpt_dom import ChatGPTDom

        self._dom = ChatGPTDom(self)
        # Phase 5 PR4: streaming completion detection (Phase-1 appear loop +
        # Phase-2 stream loop) extracted into CompletionDetector. Lazy import
        # for the same reason; the detector reaches through this driver for
        # _js_strict, _fetch_end_turn_for_turn,
        # _get_live_conversation_id_best_effort, and reads _current_conv_id
        # (read-only — never assigned by the detector). It yields delta chunks
        # only; the terminal stop chunk and the _current_conv_id mutation stay
        # in send_and_stream.
        from .completion_detector import CompletionDetector

        self._completion = CompletionDetector(self)

    async def _attach_identity_listener(self) -> None:
        """A2: attach (or re-attach) the identity listener on the current ws.

        Called from ``connect()`` and ``reconnect()`` after the reader loop is
        running. The listener registers its ``Network.requestWillBeSent``
        handler on ``self._cdp_event_handlers`` and enables the Network domain
        for POST-body capture. Best-effort: a failure logs and leaves the
        listener unready — ``send_and_stream`` will fall back to dual-anchor
        correlation on the next send via the pre-send health check.
        """
        # Lazy import to avoid the module-load circular dependency
        # (identity_listener imports nothing from cdp_driver, but keeping
        # the pattern consistent with BackendClient/CompletionDetector).
        from .identity_listener import IdentityListener

        if self._identity_listener is None:
            self._identity_listener = IdentityListener(self)
        # Re-attach is idempotent: detach clears the old handler, attach
        # re-registers and re-enables Network on the new websocket.
        self._identity_listener.detach()
        try:
            await self._identity_listener.attach()
        except Exception as e:
            logger.warning("identity_listener_attach_failed (will degrade to dual-anchor): %s", e)

    async def connect(self) -> None:
        """Connect to Chrome's CDP and authenticate.

        Tab isolation: creates a dedicated chatgpt.com tab via Target.createTarget
        so this process owns its own DOM (no cross-process tab sharing). Falls back
        to the shared-tab discover-and-grab pattern if createTarget fails.

        If already connected (e.g. Service reconnects after login), reuses the
        existing owned tab instead of creating a new one.
        """
        # If we already own a tab from a prior connect attempt, reuse it
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await asyncio.wait_for(self._reader_task, timeout=2)
            except (TimeoutError, asyncio.CancelledError):
                pass
            self._reader_task = None

        # Resolve which tab to attach to, in priority order. The strategy is
        # governed by self.tab_mode:
        #
        #   "owned" (default, multi-session safe): each driver creates its own
        #     chatgpt.com tab via Target.createTarget. Two simultaneous drivers
        #     get two DOMs and cannot navigate each other's tab. Adoption is
        #     skipped unless _target_id is already set (reconnect/restart).
        #
        #   "adopt" (single-process compat): reuse an existing chatgpt.com tab
        #     when present (the pre-multi-session behavior). Cheaper on tab
        #     count, but two drivers adopting the same tab will contend on the
        #     shared DOM — only safe when you know there's a single driver.
        #
        #   1. Re-attach to a tab we already know about (_target_id set from a
        #      prior connect), whether we created it or adopted it. Both modes.
        #   2. owned mode → create a new owned tab.
        #      adopt mode → adopt an existing chatgpt.com tab, else create.
        #   3. Fallback (both modes): attach to any available page tab.
        ws_url = None
        if self._target_id:
            # Reuse the tab we already attached to on a prior connect attempt.
            ws_url = self._find_owned_tab_ws()
            if ws_url:
                logger.info("Reusing tab: %s", self._target_id)
        if not ws_url and self._existing_target:
            raise RuntimeError("The browser tab selected at sign-in is unavailable")
        if not ws_url and self.tab_mode == "adopt":
            # Single-process compat: try to adopt an existing chatgpt.com tab.
            ws_url = self._adopt_existing_chatgpt_tab()
        if not ws_url:
            # Registry reclaim (R3): before creating a new tab, check if THIS
            # instance owned a tab in a prior run that's still alive. Reclaim
            # is instance-scoped and lease-protected — never cross-session
            # adoption, never steals a live owner's tab. Skipped in adopt mode.
            if self._tab_registry:
                try:
                    live_ids = await self._live_target_ids()
                    reclaimed = self._tab_registry.reclaim(live_ids)
                    if reclaimed:
                        self._target_id = reclaimed
                        self._owns_target = True
                        ws_url = self._find_owned_tab_ws()
                        if ws_url:
                            logger.info(
                                "Reclaimed owned tab from registry: %s (instance %s)",
                                reclaimed,
                                self.instance_id,
                            )
                except Exception as e:
                    logger.debug("Tab registry reclaim failed (will create new): %s", e)
        if not ws_url:
            # Default path (owned mode) and adopt-mode fallback: create a new
            # dedicated tab so this driver owns its own DOM.
            try:
                ws_url = await self._create_owned_tab()
                logger.info("Connected via owned tab: %s", self._target_id)
                # Record the new tab in the registry so a restart can reclaim it.
                if self._tab_registry and self._target_id:
                    try:
                        self._tab_registry.record(self._target_id)
                    except Exception as e:
                        logger.debug("Tab registry record failed: %s", e)
            except OwnedTabRequiredError:
                # Never swallow the parallel-mode fail-closed signal — it must
                # propagate as REST 503 / MCP isError, not become a login wait.
                raise
            except Exception as e:
                if self._parallel_tabs:
                    # Parallel mode: refuse the shared-tab fallback. A fallback
                    # tab cannot be per-target locked, so silently adopting one
                    # would reintroduce the split-brain the bundle eliminates.
                    raise OwnedTabRequiredError(
                        f"Owned-tab creation failed in parallel mode; refusing "
                        f"shared-tab fallback: {e}"
                    ) from e
                if self.tab_mode == "owned":
                    # Owned mode: never adopt an arbitrary tab. The adopt
                    # fallback (_find_page_ws) picks ANY chatgpt.com tab,
                    # which could belong to another process — causing two
                    # drivers to race on the same tab. Fail closed with
                    # OwnedTabRequiredError (consistent with reconnect path)
                    # so callers have one stable failure contract.
                    # (ChatGPT design review, conv 6a507b4c + 6a526e19.)
                    raise OwnedTabRequiredError(
                        f"Owned-tab creation failed and shared-tab fallback "
                        f"is disabled in owned mode: {e}"
                    ) from e
                logger.warning("Tab isolation failed (%s) — falling back to shared tab", e)
                self._target_id = None
                self._owns_target = False
                ws_url = await self._find_page_ws()
        # Keepalive: ping every 20s, allow 10s for pong response. This is
        # the pre-A2 production value (set during parallel-tabs PR2); the A2
        # plan proposed ping_timeout=60, but the existing value of 10 passed
        # the post-idle survival test (130s idle, listener stayed alive) and
        # is tighter against transient stalls. Kept deliberately; see PR #39
        # review finding #4.
        self._ws = await websockets.connect(
            ws_url,
            max_size=100 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=10,
        )
        self._reader_task = asyncio.create_task(self._reader_loop())
        logger.info("CDP connected to Chrome")
        # A2: attach the identity listener now that the reader loop is running.
        # Persistent from connect — re-attached on reconnect. The listener
        # registers its Network.requestWillBeSent handler on the dispatch
        # table (Step 1) and enables the Network domain for POST-body capture.
        await self._attach_identity_listener()
        # Wait for the freshly-grabbed tab to actually be on chatgpt.com before
        # fetching the token — see _wait_for_chatgpt_ready. Without this the
        # fetch races the page load and returns an empty accessToken, killing
        # the MCP process on startup. Best-effort: a False return falls through
        # to _refresh_token, which has its own retry loop as a safety net.
        await self._wait_for_chatgpt_ready()
        await self._refresh_token()
        # Establish the send-readiness invariant before connect() returns: a
        # connected driver must be able to type a message. connect() may have
        # attached to a chatgpt.com/ home/landing tab (or adopted an arbitrary
        # existing tab) that is auth-valid but lacks the composer — without
        # this, the next type_message raises "No composer found" and surfaces
        # as an opaque 500. Done AFTER auth so we never navigate on an
        # unauthenticated page. Best-effort: a failure logs and falls through
        # (send_and_stream has its own defensive check); it does not abort
        # startup, since reads (list_models etc.) work without a composer.
        try:
            await self._ensure_send_ready()
        except Exception as e:
            logger.warning(
                "connect(): send-readiness not established (%s) — reads still "
                "work; sends will fail until the tab reaches a chat page",
                e,
            )
        # Start the heartbeat lease for our owned tab (R3), so a long
        # generation (60-90s) doesn't let the lease expire and let another
        # process reclaim our tab mid-stream. Background task, cancelled in
        # close(). Also opportunistically heartbeats on send/connect.
        self._start_heartbeat()

    def _start_heartbeat(self) -> None:
        """Start the background heartbeat task for the owned-tab lease."""
        if self._heartbeat_task and not self._heartbeat_task.done():
            return
        if not self._tab_registry:
            return
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def _heartbeat_loop(self) -> None:
        """Refresh this instance's tab lease every HEARTBEAT_INTERVAL_SECONDS.

        Runs for the driver's lifetime so a 90s generation can't expire the
        60s TTL. Self-healing: a single heartbeat exception is logged and the
        loop continues — if the task died, the lease would expire and another
        process could reclaim our tab mid-session (ensure_current_conversation
        guards wrong-conversation sends, but not the tab being closed/reused).
        Only CancelledError (close/shutdown) stops the loop.
        """
        from .tab_registry import HEARTBEAT_INTERVAL_SECONDS

        try:
            while True:
                try:
                    await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
                    self._tab_registry.heartbeat(self._target_id)
                except asyncio.CancelledError:
                    raise  # shutdown — let it propagate
                except Exception as e:
                    logger.warning("Heartbeat failed (will retry): %s", e)
        except asyncio.CancelledError:
            pass

    async def _live_target_ids(self) -> set[str]:
        """Return the set of currently-live page target IDs from /json/list."""
        import urllib.request

        try:
            loop = asyncio.get_event_loop()

            def _fetch():
                with urllib.request.urlopen(
                    f"http://localhost:{self.port}/json", timeout=5
                ) as resp:
                    import json as _json

                    targets = _json.loads(resp.read())
                return {t.get("id") for t in targets if t.get("type") == "page"}

            return await loop.run_in_executor(None, _fetch)
        except Exception:
            return set()

    def tab_status(self) -> dict:
        """Snapshot of this driver's tab/session state (R6 observability).

        Surfaced for logging at connect() and available for /health or
        debugging. Includes the registry entry (instance_id, target_id,
        heartbeat age) plus the live driver state (tab_mode, owns_target,
        current conversation).
        """
        status = {
            "tab_mode": self.tab_mode,
            "target_id": self._target_id,
            "owns_target": self._owns_target,
            "instance_id": self.instance_id,
            "conv_id": self._current_conv_id,
        }
        if self._tab_registry:
            status["registry"] = self._tab_registry.status()
        return status

    async def reconnect(self) -> None:
        """Reconnect after a socket drop (#4).

        Re-discovers the page websocket URL (Chrome may have restarted with a
        different one), re-opens the connection, and restarts the background
        reader. Resets stale state (#18): _current_conv_id and _current_model
        are cleared because a socket death almost certainly means the page
        navigated or the tab was closed — the old conversation/model context
        is no longer valid.

        Backoff: 3 attempts at 2s/5s/10s before giving up.
        """
        # Stop the old reader if it's still running
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await asyncio.wait_for(self._reader_task, timeout=2)
            except (TimeoutError, asyncio.CancelledError):
                pass
        self._reader_task = None
        # Close the dead socket if present
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        # Clear stale state (#18) — the page we reconnect to may be different
        self._current_conv_id = None
        # PR4: capture the pre-reconnect target so we can detect a target change
        # (drift) after a successful reconnect in parallel mode.
        _pre_reconnect_target_id = self._target_id
        self._current_model = None
        self._pending.clear()

        # Reconnect with backoff
        for attempt, delay in enumerate([2, 5, 10], 1):
            try:
                ws_url = None
                # Reuse priority mirrors connect(): re-attach to a known
                # _target_id (both modes), then honor tab_mode for the
                # create-vs-adopt decision.
                if self._target_id:
                    ws_url = self._find_owned_tab_ws()
                    if ws_url:
                        logger.info("Re-finding tab: %s", self._target_id)
                if not ws_url and self.tab_mode == "adopt":
                    ws_url = self._adopt_existing_chatgpt_tab()
                if not ws_url:
                    logger.info("No reusable tab — creating new one")
                    try:
                        ws_url = await self._create_owned_tab()
                    except Exception as create_err:
                        if self._parallel_tabs:
                            # Ownership-invariant violation: parallel mode
                            # cannot fall back to a shared tab. Raise inside
                            # the try so the OwnedTabRequiredError escape
                            # (not the broad retry) handles it.
                            raise OwnedTabRequiredError(
                                f"Reconnect owned-tab creation failed in "
                                f"parallel mode; refusing fallback: {create_err}"
                            ) from create_err
                        if self.tab_mode == "owned":
                            # Owned mode: tab creation failed and we must not
                            # fall back to adopting an arbitrary tab. Raise
                            # OwnedTabRequiredError so the reconnect retry
                            # loop doesn't swallow it.
                            raise OwnedTabRequiredError(
                                f"Reconnect owned-tab creation failed and "
                                f"shared-tab fallback is disabled in owned "
                                f"mode: {create_err}"
                            ) from create_err
                        raise
                if not ws_url:
                    if self._parallel_tabs:
                        # Parallel mode: no shared-tab fallback (split-brain guard).
                        raise OwnedTabRequiredError(
                            "Reconnect could not obtain an owned tab; refusing "
                            "shared-tab fallback in parallel mode"
                        )
                    if self.tab_mode == "owned":
                        # Owned mode: never adopt an arbitrary tab on reconnect.
                        # The adopt fallback could steal another process's tab,
                        # causing two drivers to race on the same DOM. Fail
                        # closed — raise OwnedTabRequiredError so the reconnect
                        # retry loop doesn't swallow it (it's in the immediate-
                        # raise list at line 802).
                        raise OwnedTabRequiredError(
                            "Reconnect could not obtain an owned tab and "
                            "shared-tab fallback is disabled in owned mode"
                        )
                    ws_url = await self._find_page_ws()
                self._ws = await websockets.connect(
                    ws_url,
                    max_size=100 * 1024 * 1024,
                    ping_interval=20,
                    ping_timeout=10,
                )
                self._reader_task = asyncio.create_task(self._reader_loop())
                # Same settle wait as connect() — the reconnected tab (re-found
                # or re-created) may have just navigated. See _wait_for_chatgpt_ready.
                await self._wait_for_chatgpt_ready()
                await self._refresh_token()
                logger.info("CDP reconnected on attempt %d", attempt)
                # A2: re-attach the identity listener on the new websocket.
                await self._attach_identity_listener()
                # Success: clear CDP failure history and recover a half-open
                # breaker. Only after refresh_token succeeds — a reconnect that
                # reopens the socket but can't auth isn't a clean recovery.
                if self._breakers:
                    self._breakers.record_success(BreakerKind.CDP_RECONNECT)
                # PR4 drift guard: raise if the owned target changed during
                # reconnect (parallel mode only). See _assert_reconnect_target_stable.
                self._assert_reconnect_target_stable(_pre_reconnect_target_id)
                return
            except OwnedTabRequiredError:
                # Never let the parallel-mode fail-closed signal be swallowed by
                # the reconnect retry loop / CDPReconnectError wrapping below.
                raise
            except Exception as e:
                # Transient WS/auth/CDP errors still retry (parallel mode does
                # NOT change retry policy for same-target reconnect failures —
                # only ownership-invariant violations raise OwnedTabRequiredError
                # inside the try, above).
                logger.warning("Reconnect attempt %d failed: %s", attempt, e)
                if attempt < 3:
                    await asyncio.sleep(delay)
        if self._breakers:
            self._breakers.record_failure(BreakerKind.CDP_RECONNECT)
        raise CDPReconnectError("CDP reconnect failed after 3 attempts")

    async def _find_page_ws(self) -> str:
        """Find a suitable page's websocket URL."""
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/list")
        with urllib.request.urlopen(req, timeout=5) as resp:
            targets = json.loads(resp.read())

        pages = [t for t in targets if t.get("type") == "page"]
        if not pages:
            raise RuntimeError("No browser pages found — is Chrome running with chatgpt.com?")

        # Prefer chatgpt.com page
        chatgpt = [
            t
            for t in pages
            if "chatgpt.com" in t.get("url", "") or "chatgpt.com" in t.get("title", "")
        ]
        candidates = chatgpt if chatgpt else pages

        # #16: liveness check — skip targets whose WS URL is unreachable
        # (crashed tab, about:blank after recovery, etc.)
        for target in candidates:
            ws_url = target.get("webSocketDebuggerUrl")
            if not ws_url:
                continue
            try:
                # Quick HTTP check that the page target is alive
                check_url = f"http://127.0.0.1:{self.port}/json"
                with urllib.request.urlopen(
                    urllib.request.Request(check_url), timeout=3
                ) as check_resp:
                    _alive = json.loads(check_resp.read())
                # If we can reach /json and the target has a WS URL, it's alive
                logger.info("Using page: %s", target.get("title", "")[:60])
                return ws_url
            except Exception:
                logger.debug("Target not alive: %s", target.get("title", "")[:40])
                continue
        # Fallback: return the first candidate even if liveness check failed
        target = candidates[0]
        logger.info("Using page (fallback): %s", target.get("title", "")[:60])
        return target["webSocketDebuggerUrl"]

    async def _browser_cdp(self, method: str, params: dict = None, timeout: float = 10) -> dict:
        """Reuse the local browser websocket; never replay an uncertain command."""
        from .browser_cdp_connection import BrowserCDPConnection
        if not hasattr(self, "_browser_connection"):
            self._browser_connection = BrowserCDPConnection(self.port)
        return await self._browser_connection.command(method, params, timeout)

    async def _create_owned_tab(self) -> str:
        """Create a new chatgpt.com tab and return its page WS URL.

        Calls Target.createTarget via the browser WS, stores the targetId,
        then looks up the new tab's webSocketDebuggerUrl via /json/list.
        Returns the page WS URL. Sets self._target_id.
        """
        resp = await self._browser_cdp("Target.createTarget", {"url": "https://chatgpt.com/"})
        if "error" in resp:
            raise RuntimeError(f"Target.createTarget failed: {resp['error']}")
        self._target_id = resp.get("result", {}).get("targetId")
        if not self._target_id:
            raise RuntimeError("Target.createTarget returned no targetId")
        self._owns_target = True  # we created it → close() will tear it down
        logger.info("Created owned tab: %s", self._target_id)
        # Wait for the tab to appear in /json/list, then get its WS URL
        for _ in range(20):
            targets = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{self.port}/json/list"),
                    timeout=5,
                ).read()
            )
            for t in targets:
                if t.get("id") == self._target_id:
                    ws_url = t.get("webSocketDebuggerUrl")
                    if ws_url:
                        logger.info("Owned tab WS: %s", ws_url[:80])
                        return ws_url
            await asyncio.sleep(0.5)
        raise RuntimeError(f"Created tab {self._target_id} but couldn't find its WS URL")

    def _find_owned_tab_ws(self) -> str | None:
        """Look up an owned tab's WS URL from /json/list. Returns None if gone."""
        try:
            targets = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{self.port}/json/list"),
                    timeout=5,
                ).read()
            )
            for t in targets:
                if t.get("id") == self._target_id:
                    return t.get("webSocketDebuggerUrl")
        except Exception:
            pass
        return None

    def _adopt_existing_chatgpt_tab(self) -> str | None:
        """Find an existing chatgpt.com tab in /json/list to adopt.

        ``Target.createTarget`` always opens a new tab, but at startup Chrome
        is typically already on chatgpt.com (the launch URL) and/or a prior
        service run left an owned tab behind. Reusing one of those instead of
        creating yet another keeps the tab count stable across restarts.

        Adopts (in priority order):
          1. A tab we previously owned (id == self._target_id).
          2. The first chatgpt.com page target with a live WS URL.

        Returns the WS URL and sets self._target_id / self._owns_target on a
        hit; returns None when no suitable tab exists (caller should create
        one). Never raises — a /json/list failure collapses to None.
        """
        try:
            targets = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{self.port}/json/list"),
                    timeout=5,
                ).read()
            )
        except Exception:
            return None

        # 1. A previously-owned tab we can re-attach to.
        if self._target_id:
            for t in targets:
                if t.get("id") == self._target_id:
                    ws_url = t.get("webSocketDebuggerUrl")
                    if ws_url:
                        # Ownership state is preserved — _owns_target unchanged.
                        return ws_url

        # 2. Any existing chatgpt.com page tab. Adopting it flips ownership to
        #    False so close() will NOT close it (it's not ours to close).
        for t in targets:
            if t.get("type") != "page":
                continue
            url = t.get("url", "")
            title = t.get("title", "")
            if "chatgpt.com" not in url and "chatgpt.com" not in title:
                continue
            ws_url = t.get("webSocketDebuggerUrl")
            if not ws_url:
                continue
            self._target_id = t.get("id")
            self._owns_target = False
            logger.info(
                "Adopted existing chatgpt.com tab: %s (will not close on shutdown)",
                self._target_id,
            )
            return ws_url

        return None

    async def _wait_for_chatgpt_ready(self) -> bool:
        """Wait for the connected tab to actually be on chatgpt.com.

        ``connect``/``reconnect`` grab a page websocket whose target exists
        milliseconds after ``Target.createTarget`` — before the page has
        navigated to chatgpt.com. A relative ``fetch('/api/auth/session')``
        fired against that cold tab resolves against the wrong origin (e.g.
        ``about:blank``) and returns an empty accessToken, tripping the auth
        gate and killing the MCP process on startup.

        Polls until ``location.href`` is on chatgpt.com AND ``readyState`` is
        past 'loading'. The token fetch only needs the page to be on the right
        origin with cookies attached — the full SPA (#prompt-textarea) is not
        required, so this is lighter than the ``navigate_*`` readiness checks.

        Mirrors ``_wait_for_login`` (conftest.py): uses the soft ``_js``
        evaluator so a transient CDP error collapses to '' instead of aborting,
        and never raises — a False return falls through to ``_refresh_token``,
        whose own retry loop is the safety net.

        Returns True if ready within the deadline, False on timeout.
        """
        deadline = time.monotonic() + _CONNECT_READY_TIMEOUT
        while time.monotonic() < deadline:
            try:
                raw = await self._js(
                    "(function(){"
                    "  return JSON.stringify({"
                    "    href: location.href,"
                    "    ready: document.readyState"
                    "  });"
                    "})()"
                )
                state = json.loads(raw) if raw else {}
                if "chatgpt.com" in (state.get("href") or "") and state.get("ready") != "loading":
                    return True
            except (ValueError, TypeError):
                pass
            await asyncio.sleep(0.5)
        logger.warning(
            "Owned tab did not report chatgpt.com ready within %ds — "
            "proceeding (token refresh will retry)",
            _CONNECT_READY_TIMEOUT,
        )
        return False

    async def _refresh_token(self) -> None:
        """Get a fresh access token from /api/auth/session, with retry.

        Delegated to BackendClient (Phase 5 PR1 extraction). Kept as a thin
        delegator so callers, reconnect/connect paths, and test stubs that
        patch ``driver._refresh_token`` keep working unchanged.
        """
        await self._backend_client._refresh_token()

    # ── CDP primitives ────────────────────────────────────────

    async def _reader_loop(self) -> None:
        """Background reader: sole consumer of self._ws.recv().

        Delegated to CDPTransport (Phase 5 PR2 extraction). Preserved exactly:
        sole ``_ws.recv()`` consumer, routes responses to ``_pending`` by id,
        fails all pending futures on socket close.
        """
        await self._transport._reader_loop()

    async def _cdp(
        self, method: str, params: dict = None, timeout: float = 15, _retry: bool = True
    ) -> dict:
        """Send a CDP command and await its response.

        Delegated to CDPTransport (Phase 5 PR2 extraction). Preserved exactly:
        id-keyed future routing, one reconnect-and-retry through
        ``self.reconnect()`` on socket death (Layer-2 breaker semantics stay
        there), ``_retry`` recursion guard.
        """
        return await self._transport._cdp(method, params, timeout, _retry)

    @staticmethod
    def _should_reconnect(exc: Exception) -> bool:
        """True for socket-death signatures; False otherwise.

        Delegated to CDPTransport (Phase 5 PR2 extraction). Pure classifier,
        no state."""
        from .cdp_transport import CDPTransport

        return CDPTransport._should_reconnect(exc)

    async def _js(self, expr: str, timeout: float = 15) -> str:
        """Soft ``Runtime.evaluate`` — returns "" on failure.

        Delegated to CDPTransport (Phase 5 PR2 extraction)."""
        return await self._transport._js(expr, timeout)

    async def _js_with_data(self, expr_template: str, data: dict, timeout: float = 15) -> str:
        """Evaluate JS with safely injected ``__D`` data variables (soft).

        Delegated to CDPTransport (Phase 5 PR2 extraction)."""
        return await self._transport._js_with_data(expr_template, data, timeout)

    async def _js_strict(self, expr: str, timeout: float = 15) -> str:
        """Strict ``Runtime.evaluate`` — raises CDPJSError on failure.

        Delegated to CDPTransport (Phase 5 PR2 extraction)."""
        return await self._transport._js_strict(expr, timeout)

    async def _js_with_data_strict(
        self, expr_template: str, data: dict, timeout: float = 15
    ) -> str:
   
... [Output truncated]