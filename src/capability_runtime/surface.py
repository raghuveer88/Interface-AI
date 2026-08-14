from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Protocol, cast

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Frame,
    FrameLocator,
    Locator,
    Page,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pydantic import Field

from capability_runtime.contracts import (
    Action,
    ActionType,
    Condition,
    ConditionKind,
    LocatorCandidate,
    LocatorStrategy,
    StrictModel,
    TargetDescriptor,
)


class ObservationControl(StrictModel):
    ref: str
    role: str
    name: str
    tag: str
    value: str = ""
    disabled: bool = False
    frame: str = "main"


class Observation(StrictModel):
    location: str
    title: str
    visible_text: str = Field(max_length=6_000)
    controls: list[ObservationControl]
    frame_locations: dict[str, str] = Field(default_factory=dict)
    fingerprint: str


class SurfaceError(RuntimeError):
    pass


class TargetResolutionError(SurfaceError):
    def __init__(self, target: TargetDescriptor, attempts: list[str]) -> None:
        message = f"could not uniquely resolve '{target.semantic_name}': {'; '.join(attempts)}"
        super().__init__(message)
        self.target = target
        self.attempts = attempts


class ConditionNotMetError(SurfaceError):
    def __init__(self, condition: Condition, observed: str) -> None:
        super().__init__(f"condition not met: {condition.kind} expected {condition.expected}")
        self.condition = condition
        self.observed = observed


class SurfaceAdapter(Protocol):
    @property
    def session_id(self) -> str: ...

    @property
    def location(self) -> str: ...

    @property
    def locations(self) -> list[str]: ...

    def start(self, entrypoint: str) -> None: ...

    def observe(self) -> Observation: ...

    def target_from_ref(self, ref: str) -> TargetDescriptor: ...

    def act(self, action: Action) -> None: ...

    def check(self, condition: Condition) -> tuple[bool, str]: ...

    def extract_text(self, target: TargetDescriptor) -> str: ...

    def capture_screenshot(self, path: Path) -> Path: ...

    def capture_dom(self) -> str: ...


Scope = Page | Frame | FrameLocator


class BrowserSurface:
    """Playwright implementation of the surface seam used by both discovery and replay."""

    def __init__(
        self,
        *,
        headless: bool = True,
        action_timeout_ms: int = 7_000,
        session_id: str = "browser-session",
    ) -> None:
        self.headless = headless
        self.action_timeout_ms = action_timeout_ms
        self._session_id = session_id
        self._playwright: Any | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._targets: dict[str, TargetDescriptor] = {}

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def page(self) -> Page:
        if self._page is None:
            raise SurfaceError("surface has not been started")
        return self._page

    @property
    def location(self) -> str:
        return self.page.url

    @property
    def locations(self) -> list[str]:
        return [
            frame.url
            for frame in self.page.frames
            if frame.url and not frame.url.startswith("about:")
        ]

    def __enter__(self) -> BrowserSurface:
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=self.headless)
        self._context = self._browser.new_context(
            viewport={"width": 1365, "height": 900},
            color_scheme="light",
        )
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.action_timeout_ms)
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._context:
            self._context.close()
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()

    def start(self, entrypoint: str) -> None:
        self.page.goto(entrypoint, wait_until="domcontentloaded")
        self.page.wait_for_load_state("domcontentloaded")
        # Child frames can initially exist as about:blank and then be replaced by the
        # actual named frame. Waiting here avoids recording an unstable frame index.
        for frame in self.page.frames:
            if frame != self.page.main_frame:
                try:
                    frame.wait_for_load_state("domcontentloaded", timeout=self.action_timeout_ms)
                except PlaywrightTimeoutError:
                    continue

    def observe(self) -> Observation:
        self._targets.clear()
        controls: list[ObservationControl] = []
        visible_parts: list[str] = []
        frame_locations: dict[str, str] = {}

        scopes: list[tuple[str, Frame, list[LocatorCandidate]]] = [
            ("main", self.page.main_frame, [])
        ]
        for index, frame in enumerate(self.page.frames):
            if frame == self.page.main_frame:
                continue
            frame_name = frame.name or f"frame-{index}"
            frame_selector = (
                f'iframe[name="{_css_string(frame.name)}"]'
                if frame.name
                else f"iframe:nth-of-type({index})"
            )
            frame_path = [
                LocatorCandidate(
                    strategy=LocatorStrategy.CSS,
                    value=frame_selector,
                    stability="high" if frame.name else "low",
                )
            ]
            scopes.append((frame_name, frame, frame_path))
            frame_locations[frame_name] = frame.url

        for frame_name, frame, frame_path in scopes:
            snapshot = cast(dict[str, Any], frame.evaluate(_OBSERVATION_SCRIPT))
            text = str(snapshot.get("text", "")).strip()
            if text:
                visible_parts.append(f"[{frame_name}]\n{text[:2500]}")
            for index, item in enumerate(cast(list[dict[str, Any]], snapshot.get("controls", []))):
                ref = f"{frame_name}:{index}"
                control = ObservationControl(
                    ref=ref,
                    role=str(item.get("role") or "generic"),
                    name=str(item.get("name") or "").strip()[:200],
                    tag=str(item.get("tag") or "").lower(),
                    value=str(item.get("value") or "")[:300],
                    disabled=bool(item.get("disabled")),
                    frame=frame_name,
                )
                controls.append(control)
                self._targets[ref] = _descriptor_from_control(control, item, frame_path)

        fingerprint_data = [
            {"role": control.role, "name": control.name, "frame": control.frame}
            for control in controls
        ]
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_data, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return Observation(
            location=self.page.url,
            title=self.page.title(),
            visible_text="\n\n".join(visible_parts)[:6000],
            controls=controls,
            frame_locations=frame_locations,
            fingerprint=f"sha256:{fingerprint}",
        )

    def target_from_ref(self, ref: str) -> TargetDescriptor:
        try:
            return self._targets[ref]
        except KeyError as exc:
            raise TargetResolutionError(
                TargetDescriptor(
                    semantic_name=f"unknown observation reference {ref}",
                    candidates=[LocatorCandidate(strategy=LocatorStrategy.CSS, value="invalid")],
                ),
                ["the model referenced a control absent from the latest observation"],
            ) from exc

    def act(self, action: Action) -> None:
        try:
            if action.type == ActionType.NAVIGATE:
                assert action.value is not None
                self.page.goto(action.value, wait_until="domcontentloaded")
                return
            assert action.target is not None
            locator = self.resolve_target(action.target)
            if action.type == ActionType.CLICK:
                frame = self._frame_for(action.target)
                before = {
                    "url": frame.url,
                    "html": frame.evaluate("document.documentElement.outerHTML"),
                }
                locator.click()
                frame.wait_for_function(
                    """
                    before => location.href !== before.url
                      || document.documentElement.outerHTML !== before.html
                    """,
                    arg=before,
                    timeout=self.action_timeout_ms,
                )
            elif action.type == ActionType.TYPE:
                assert action.value is not None
                locator.fill(action.value)
            elif action.type == ActionType.SELECT:
                assert action.value is not None
                locator.select_option(label=action.value)
            elif action.type == ActionType.PRESS_KEY:
                assert action.key is not None
                locator.press(action.key)
            else:
                raise SurfaceError(f"unsupported browser action: {action.type}")
        except PlaywrightError as exc:
            raise SurfaceError(f"browser action failed: {exc}") from exc

    def resolve_target(self, target: TargetDescriptor) -> Locator:
        scope = self._scope_for(target)
        attempts: list[str] = []
        for candidate in target.candidates:
            locator = self._locator(scope, candidate)
            try:
                total = locator.count()
                visible = [
                    locator.nth(index) for index in range(total) if locator.nth(index).is_visible()
                ]
            except PlaywrightError as exc:
                attempts.append(f"{candidate.strategy}: {type(exc).__name__}")
                continue
            if len(visible) == target.expected_count:
                return visible[0]
            attempts.append(f"{candidate.strategy}: {len(visible)} visible matches ({total} total)")
        raise TargetResolutionError(target, attempts)

    def check(self, condition: Condition) -> tuple[bool, str]:
        try:
            if condition.kind == ConditionKind.TARGET_VISIBLE:
                assert condition.target is not None
                locator = self.resolve_target(condition.target)
                locator.wait_for(state="visible", timeout=condition.timeout_ms)
                return True, "target visible"
            if condition.kind == ConditionKind.TARGET_VALUE_EQUALS:
                assert condition.target is not None
                locator = self.resolve_target(condition.target)
                value = locator.input_value(timeout=condition.timeout_ms)
                return value == condition.expected, f"value={value!r}"
            if condition.kind == ConditionKind.TEXT_VISIBLE:
                scope = self._scope_for(condition.target) if condition.target else self.page
                locator = scope.get_by_text(condition.expected, exact=False).first
                locator.wait_for(state="visible", timeout=condition.timeout_ms)
                return True, f"text visible: {condition.expected}"
            if condition.kind == ConditionKind.URL_MATCHES:
                location = self._location_for(condition.target)
                return bool(re.search(condition.expected, location)), f"url={location}"
        except (PlaywrightTimeoutError, TargetResolutionError) as exc:
            return False, str(exc)
        return False, "unsupported condition"

    def extract_text(self, target: TargetDescriptor) -> str:
        try:
            return self.resolve_target(target).inner_text().strip()
        except PlaywrightError as exc:
            raise SurfaceError(f"output extraction failed: {exc}") from exc

    def capture_screenshot(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=path, full_page=True)
        return path

    def capture_dom(self) -> str:
        sections = [f"<!-- main: {self.page.url} -->\n{self.page.content()}"]
        for frame in self.page.frames:
            if frame != self.page.main_frame:
                sections.append(f"<!-- frame {frame.name}: {frame.url} -->\n{frame.content()}")
        return "\n\n".join(sections)

    def _scope_for(self, target: TargetDescriptor | None) -> Scope:
        if target is None or not target.frame_path:
            return self.page
        scope: Page | FrameLocator = self.page
        for frame_candidate in target.frame_path:
            if frame_candidate.strategy != LocatorStrategy.CSS:
                raise SurfaceError("browser frame paths currently require CSS frame anchors")
            scope = scope.frame_locator(frame_candidate.value)
        return scope

    def _location_for(self, target: TargetDescriptor | None) -> str:
        if target and target.frame_path:
            selector = target.frame_path[-1].value
            name_match = re.search(r'name=["\']([^"\']+)', selector)
            if name_match:
                frame = self.page.frame(name=name_match.group(1))
                if frame:
                    return frame.url
        return self.page.url

    def _frame_for(self, target: TargetDescriptor) -> Frame:
        if not target.frame_path:
            return self.page.main_frame
        selector = target.frame_path[-1].value
        name_match = re.search(r'name=["\']([^"\']+)', selector)
        if name_match:
            frame = self.page.frame(name=name_match.group(1))
            if frame:
                return frame
        index_match = re.search(r"nth-of-type\((\d+)\)", selector)
        child_frames = [frame for frame in self.page.frames if frame != self.page.main_frame]
        if index_match:
            index = int(index_match.group(1)) - 1
            if 0 <= index < len(child_frames):
                return child_frames[index]
        raise SurfaceError(f"could not resolve live frame for {selector!r}")

    @staticmethod
    def _locator(scope: Scope, candidate: LocatorCandidate) -> Locator:
        if candidate.strategy == LocatorStrategy.ROLE:
            return scope.get_by_role(
                cast(Any, candidate.role), name=candidate.value, exact=candidate.exact
            )
        if candidate.strategy == LocatorStrategy.LABEL:
            return scope.get_by_label(candidate.value, exact=candidate.exact)
        if candidate.strategy == LocatorStrategy.TEXT:
            return scope.get_by_text(candidate.value, exact=candidate.exact)
        if candidate.strategy == LocatorStrategy.ATTRIBUTE:
            assert candidate.attribute is not None
            return scope.locator(f'[{candidate.attribute}="{_css_string(candidate.value)}"]')
        return scope.locator(candidate.value)


def _descriptor_from_control(
    control: ObservationControl,
    raw: dict[str, Any],
    frame_path: list[LocatorCandidate],
) -> TargetDescriptor:
    candidates: list[LocatorCandidate] = []
    if control.role not in {"generic", ""} and control.name:
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.ROLE,
                role=control.role,
                value=control.name,
                exact=True,
                stability="high",
            )
        )
    label = str(raw.get("label") or "").strip()
    if label:
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.LABEL,
                value=label,
                exact=True,
                stability="high",
            )
        )
    name_attribute = str(raw.get("nameAttribute") or "").strip()
    if name_attribute:
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.ATTRIBUTE,
                attribute="name",
                value=name_attribute,
                stability="medium",
            )
        )
    element_id = str(raw.get("id") or "").strip()
    if element_id:
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.CSS,
                value=f"#{_css_identifier(element_id)}",
                stability="medium",
            )
        )
    if control.tag in {"button", "a"} and control.name:
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.TEXT,
                value=control.name,
                exact=True,
                stability="medium",
            )
        )
    if not candidates:
        fallback = str(raw.get("selector") or control.tag)
        candidates.append(
            LocatorCandidate(
                strategy=LocatorStrategy.CSS,
                value=fallback,
                stability="low",
            )
        )
    return TargetDescriptor(
        semantic_name=control.name or f"{control.tag} control",
        candidates=candidates,
        frame_path=frame_path,
        expected_count=1,
    )


def _css_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _css_identifier(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", lambda match: f"\\{ord(match.group(0)):x} ", value)


_OBSERVATION_SCRIPT = """
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
  };
  const implicitRole = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (['submit', 'button', 'reset'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      return 'textbox';
    }
    return 'generic';
  };
  const labelText = (el) => {
    if (el.labels && el.labels.length) return [...el.labels].map(x => x.innerText.trim()).join(' ');
    const parent = el.closest('label');
    return parent ? parent.innerText.trim() : '';
  };
  const accessibleName = (el) => {
    return (el.getAttribute('aria-label') || labelText(el) || el.innerText ||
      el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('value') || '').trim();
  };
  const elements = [...document.querySelectorAll('button,input,select,textarea,a[href],[role="button"]')]
    .filter(visible);
  return {
    text: (document.body?.innerText || '').trim(),
    controls: elements.map((el) => ({
      tag: el.tagName.toLowerCase(),
      role: implicitRole(el),
      name: accessibleName(el),
      label: labelText(el),
      value: el.tagName.toLowerCase() === 'select' ? el.options[el.selectedIndex]?.text || '' : el.value || '',
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      id: el.id || '',
      nameAttribute: el.getAttribute('name') || '',
      selector: el.id ? '#' + CSS.escape(el.id) : el.tagName.toLowerCase()
    }))
  };
}
"""
