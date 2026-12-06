"""#994 -- the general-GUI dispatch kind: one shaped, claimable GUI task.

The Driver Manager's claim grammar knew only lane classes: every dispatch
it could claim delivered text to a FreeBuff lane session or restarted one.
A general GUI task -- launch an application, type into it, save its work to
a named file, close it -- matched no class, so an owner-ordered GUI
operation (the Kalshi shadow run is the instance that named the gap) had to
be routed around the driver entirely. This module is the missing class.

The kind is one declared action, ``gui_task``, in the closed vocabulary
(:mod:`driver_core.actions`), with four parameters and no others:

* ``app``       -- a logical application name from the code-owned launch
  allowlist (``config.APP_ALLOWLIST``), never a path or a command;
* ``text``      -- the literal string to type, from the caller, never from
  a model (the same provenance rule as every other action's parameters);
* ``save_as``   -- the file the application's save gesture is aimed at, or
  ``None`` for no save step;
* ``close_app`` -- whether the task closes the application when it ends.

The steps are *derived* from the parameters, deterministically, by
:func:`parse_gui_task`: launch, then type when there is text, then save
when a file was named, then close when asked. A caller cannot reorder
them, skip the locate check, or invent a fifth step, because the plan is
data this module builds rather than a sequence the caller supplies.

**Fail-closed is the kind's defining property.** After launching, the
runner locates the application through the window manager's own report
(:func:`driver_core.osal.describe_screen`) before any input exists. An
application that cannot be located produces the named verdict
:data:`VERDICT_APP_NOT_LOCATED` and the run stops: no type, no save
gesture, no close -- zero input sent. Every later refusal is likewise a
named verdict carried on the discharge record rather than an exception or
a silent partial success, because a filing that says "it mostly worked"
is how a driver ends up typing into the wrong window.

**Focus is evidenced, never assumed.** Locating the application names
the window the report describes; it does not prove the foreground is
still that window when a keystroke lands -- the battery re-run of
2026-12-05 typed "hello world" into a foreground CMD window because the
type path never checked. So the locate step also binds the target's
identity evidence (image path, command line, creation record -- the
:func:`driver_core.osal.process_evidence` triple, never a PID alone),
and before every input step the hand re-evidences the foreground
process against that target. A foreground that is a different process,
or one that cannot be identified at all, discharges under
:data:`VERDICT_FOCUS_NOT_ON_TARGET` with zero further input: the check
is the type path's form of the evidence discipline the close path
already carries.

**Verification is bound to the discharge.** The runner captures a
screenshot at each checkpoint -- after open, after typing, after close --
through the existing capture machinery (:func:`driver_core.osal.
capture_screen` for the frame, :func:`driver_core.capture_hand.
frame_fingerprint` for its digest) and binds each frame's path and
fingerprint into the discharge record (:data:`DISCHARGE_SCHEMA`). A
checkpoint whose frame cannot be taken or fingerprinted is itself a named
verdict, not a gap in the record: a discharge that claims a checkpoint it
cannot show is the claim this package exists to refuse.

**One claim path.** The kind adds no claim, lease or receipt machinery of
its own. :func:`gui_task_execute` is an execute-tier callable for
:class:`driver_core.mission_executor.MissionExecutor`, so a GUI task is
claimed, read back, heartbeated and discharged (receipt filed, claim
finished) by exactly the machine every other mission rides; on success the
receipt's evidence *is* the discharge record, which is how battery filings
link the checkpoint screenshots. The registry handler in
:mod:`driver_core.executor_registry` is the same runner behind the
executor tier's consent gate, registered only when writes *and*
application launching are both enabled -- the kind launches applications,
so write authority alone does not enable it.

The runner talks to the machine through a **hand** -- a small protocol of
seven methods -- because the gestures are the platform's and the policy is
this module's. :class:`OsalGuiHand` is the production hand and reaches the
machine only through :mod:`driver_core.osal`, the one OS-boundary module.
Tests supply a fake hand and never touch a desktop.
"""
import os
import time

from . import capture_hand, osal
from .config import APP_ALLOWLIST
from .errors import VocabularyError
from .mission import MissionRefused

#: The action name this kind declares in the vocabulary. One name, one
#: home: the parser, the registry handler and the mission adapter all read
#: it from here.
GUI_TASK_ACTION = "gui_task"

#: The discharge record's schema name, versioned like every other record
#: this package carries.
DISCHARGE_SCHEMA = "gui-discharge@1"

#: The verdict a completed task discharges under.
VERDICT_COMPLETED = "completed"

#: The application is not in the code-owned launch allowlist. Refused
#: before anything is started: an undeclared name is not a spelling to
#: guess at, it is a declaration nobody made.
VERDICT_APP_NOT_DECLARED = "gui_app_not_declared"

#: The allowlist names the application but the platform launcher refused
#: or failed to hand off.
VERDICT_LAUNCH_FAILED = "gui_launch_failed"

#: The application could not be located in the foreground after launch (or
#: was no longer there when a later step needed it). The fail-closed
#: verdict: when it is the verdict, no input was sent after the failed
#: locate, and when it happens at the open checkpoint no input was sent
#: at all.
VERDICT_APP_NOT_LOCATED = "gui_app_not_located"

#: The foreground process at an input step is not the dispatch's
#: creation-identified target -- a different process holds the foreground,
#: or the foreground process cannot be identified by evidence at all.
#: The focus verdict: when it is the verdict, no input was sent at or
#: after the step whose check failed, because typing on a located-once
#: assumption is how text lands in the wrong window.
VERDICT_FOCUS_NOT_ON_TARGET = "gui_focus_not_on_target"

#: An input gesture was refused by the input backend.
VERDICT_INPUT_REFUSED = "gui_input_refused"

#: The save gesture was refused or failed part-way.
VERDICT_SAVE_FAILED = "gui_save_failed"

#: The close gesture was sent but the application is still in the
#: foreground afterwards: the close did not land, and the record says so
#: instead of claiming a clean stop.
VERDICT_CLOSE_UNCONFIRMED = "gui_close_unconfirmed"

#: A checkpoint's screenshot could not be captured or fingerprinted, so
#: the checkpoint cannot be verified and the run stops there.
VERDICT_SCREENSHOT_UNAVAILABLE = "gui_screenshot_unavailable"

#: Checkpoint names, in the order a full task reaches them. Declared as
#: data so a filing can assert against the declaration.
CHECKPOINT_AFTER_OPEN = "after_open"
CHECKPOINT_AFTER_TYPE = "after_type"
CHECKPOINT_AFTER_CLOSE = "after_close"
CHECKPOINTS = (CHECKPOINT_AFTER_OPEN, CHECKPOINT_AFTER_TYPE,
               CHECKPOINT_AFTER_CLOSE)

#: The parameters the vocabulary declares for the kind. Kept beside the
#: parser so the two cannot drift: ``actions`` declares the names, this
#: module owns their meaning.
GUI_TASK_PARAMS = ("app", "text", "save_as", "close_app")


class GuiTaskRefused(VocabularyError):
    """A GUI task that may not run, with its discharge record attached.

    Raised for a malformed plan (by :func:`parse_gui_task`) and by the
    mission adapter when a run discharges under a refusal verdict. The
    record travels with the refusal so the evidence a failed run produced
    -- the steps it completed, the checkpoints it bound -- is not lost at
    the tier that reports the refusal as a string.
    """

    def __init__(self, detail, *, record=None):
        super().__init__(detail)
        self.record = record


def parse_gui_task(params):
    """Validate one ``gui_task`` parameter set and derive its plan.

    The plan is plain data: the normalised parameters plus the step list
    they imply, in the only order the kind performs them. Refusals name
    the parameter that stopped the parse. Declaration checks that are
    about the machine rather than the shape -- whether the application is
    allowlisted, whether it can be located -- belong to the run, where
    they become verdicts on the discharge record instead of exceptions.
    """
    if not isinstance(params, dict):
        raise GuiTaskRefused(
            f"a gui_task's params must be a mapping, got "
            f"{type(params).__name__}")
    unknown = sorted(set(params) - set(GUI_TASK_PARAMS))
    if unknown:
        raise GuiTaskRefused(
            f"gui_task declares {list(GUI_TASK_PARAMS)}; unknown "
            f"parameter(s) {unknown}")
    missing = sorted(set(GUI_TASK_PARAMS) - set(params))
    if missing:
        raise GuiTaskRefused(
            f"gui_task is missing required parameter(s) {missing}")

    app = params["app"]
    if not isinstance(app, str) or not app.strip():
        raise GuiTaskRefused(
            f"gui_task needs an application name, got {app!r}")
    text = params["text"]
    if not isinstance(text, str):
        raise GuiTaskRefused(
            f"gui_task's text must be a string, got "
            f"{type(text).__name__}")
    save_as = params["save_as"]
    if save_as is not None and (not isinstance(save_as, str)
                                or not save_as.strip()):
        raise GuiTaskRefused(
            f"gui_task's save_as must be None or a non-blank file name, "
            f"got {save_as!r}")
    close_app = params["close_app"]
    if not isinstance(close_app, bool):
        raise GuiTaskRefused(
            f"gui_task's close_app must be a boolean, got {close_app!r}")

    steps = ["launch"]
    if text:
        steps.append("type")
    if save_as is not None:
        steps.append("save")
    if close_app:
        steps.append("close")
    return {"app": app.strip().lower(), "text": text,
            "save_as": save_as, "close_app": close_app, "steps": steps}


#: How the production hand confirms a close: the foreground is re-read
#: this many times, this far apart, before the close is called unlanded
#: and the termination fallback is considered. The whole window is under
#: a second -- a window that is going to close on a gesture does so at
#: once, and a longer wait would only delay the fallback that exists
#: for the windows that never do.
CLOSE_CONFIRM_ATTEMPTS = 10
CLOSE_CONFIRM_INTERVAL = 0.1


class OsalGuiHand:
    """The production hand: every gesture reaches the machine via osal.

    The allowlist lookup mirrors :func:`driver_core.executor_registry`'s
    ``launch_app`` handler -- the logical name resolves against
    ``APP_ALLOWLIST`` and only the declared platform value reaches the
    launcher -- because a second, different resolution rule for the same
    declaration is exactly the divergence the allowlist exists to prevent.
    """

    def __init__(self, *, sleep=None):
        # A seam, like the runner's clock: the close confirmation polls
        # on this, and a test that scripts the foreground never waits.
        self._sleep = time.sleep if sleep is None else sleep
        # The dispatch's target, bound by locate() as identity evidence
        # (the process_evidence triple) at the moment the foreground is
        # confirmed to be the located application. focus_check() reads
        # it; nothing else writes it.
        self._target = None

    def launch(self, app):
        """``(output, detail)``: start one allowlisted application."""
        declaration = APP_ALLOWLIST.get(app)
        if declaration is None:
            return None, (f"app {app!r} is not in the declared launch "
                          f"allowlist; declared: {sorted(APP_ALLOWLIST)}")
        platform = osal.platform_name()
        executable = declaration.get(platform)
        if not executable:
            return None, (f"app {app!r} has no launch declaration for "
                          f"{platform}; declared platforms: "
                          f"{sorted(declaration)}")
        return osal.launch_app(app, executable)

    def locate(self, app):
        """``(fields, detail)``: the foreground window, if it is this app.

        The window manager's report is the fact; a title or process name
        that matches neither the logical name nor the declared
        executable's stem is a different application's window, and the
        honest answer is "not located" with what *is* in the foreground
        named in the detail.
        """
        fields, detail = osal.describe_screen()
        if fields is None:
            return None, detail
        foreground = str(fields.get("foreground_app") or "").casefold()
        title = str(fields.get("window_title") or "").casefold()
        needles = {app.casefold()}
        declaration = APP_ALLOWLIST.get(app) or {}
        executable = declaration.get(osal.platform_name())
        if executable:
            stem = os.path.basename(executable).casefold()
            needles.add(stem[:-4] if stem.endswith(".exe") else stem)
        if any(needle and (needle in foreground or needle in title)
               for needle in needles):
            # The foreground is confirmed as this application; bind its
            # process identity as the dispatch's target, so the input
            # steps can prove the foreground is still this process
            # rather than assume the launch's focus survived. A platform
            # with no evidence reader leaves the target unbound, and
            # focus_check() then refuses: unprovable is not on-target.
            self._target = osal.foreground_window_process()
            return fields, ""
        return None, (f"the foreground window is "
                      f"{fields.get('foreground_app')!r} "
                      f"({fields.get('window_title')!r}), not {app!r}")

    def focus_check(self):
        """``(ok, detail)``: is the foreground the target process?

        The type path's evidence discipline, mirroring the close path's:
        the foreground window's process is evidenced at the moment of
        the check and compared to the target locate() bound -- the
        (pid, identity) pair, the creation record doing the work a PID
        alone cannot. A different process, an unidentifiable foreground,
        or a target that was never bound by evidence all refuse: the
        runner sends no input on a refusal, so the only way text is
        typed is into a foreground proven to be the target.
        """
        target = self._target
        if target is None:
            return False, ("the target process was never identified by "
                           "evidence, so no foreground can be confirmed "
                           "as the target")
        current = osal.foreground_window_process()
        if current is None:
            return False, ("the foreground window's process could not "
                           "be identified by evidence")
        if (current.get("pid"), current.get("identity")) == (
                target.get("pid"), target.get("identity")):
            return True, ""
        return False, (f"the foreground process is "
                       f"{current.get('image')!r} (pid "
                       f"{current.get('pid')}), not the target "
                       f"{target.get('image')!r} (pid "
                       f"{target.get('pid')})")

    def screenshot(self):
        """``(path, detail)``: one frame of the screen, as captured."""
        return osal.capture_screen()

    def type_text(self, text):
        """``(ok, detail)``: type a literal string into the focused window."""
        return osal.send_input("type", value=text)

    def save_as(self, path):
        """``(ok, detail)``: the application's own save gesture, aimed.

        Ctrl+S opens the save dialog in the applications this kind is
        aimed at; the file name is typed into the dialog's focused name
        field and confirmed with Enter. Each primitive goes through
        ``osal.send_input`` and the first refusal stops the gesture, so a
        save that half-happened is reported as one, by the primitive that
        refused.
        """
        for kind, value in (("key", "ctrl+s"), ("type", path),
                            ("key", "enter")):
            ok, detail = osal.send_input(kind, value=value)
            if not ok:
                return False, f"save gesture refused at {kind!r}: {detail}"
        return True, ""

    def close_app(self):
        """``(ok, detail)``: close the foreground window, confirming it.

        Alt+F4 is the gesture. On a classic window that is the whole
        story, and the confirmation -- the foreground process's identity
        evidence changing hands or vanishing -- is what lets this hand
        say the close landed. On a WinUI 3 window the gesture is a no-op
        (the mechanism battery of 2026-12-05: Alt+F4, Ctrl+W, WM_CLOSE
        and UIA close all ineffective against Windows 11's Notepad), so
        when the same evidenced process still owns the foreground after
        the confirmation window, the close falls back to terminating
        that process -- behind :func:`driver_core.osal.terminate_guarded`,
        which checks the target against the protected-process registry
        on identity evidence (image path, command line, creation record,
        never a PID alone) and refuses a protected or unidentified
        target. A refused fallback is not an input refusal: the gesture
        was sent, so this hand reports it, and the run's own locate
        check discharges the close as unconfirmed -- the honest record
        for a window that is still there.

        With no foreground evidence to confirm against (a platform with
        no evidence reader, a window that will not be evidenced), the
        gesture's own result is the answer and no fallback is attempted:
        a fallback without a target identity is the act the fence exists
        to prevent.
        """
        before = osal.foreground_window_process()
        ok, detail = osal.send_input("key", value="alt+f4")
        if not ok:
            return False, detail
        if before is None:
            return True, detail
        if self._close_confirmed(before):
            return True, (f"{detail}; the window is confirmed gone from "
                          f"the foreground" if detail else
                          "the window is confirmed gone from the "
                          "foreground")
        outcome, why = osal.terminate_guarded(before["pid"],
                                              evidence=before)
        if outcome == "terminated":
            return True, (f"the close gesture did not land on the "
                          f"foreground window; {why}")
        return True, (f"the close gesture did not land on the foreground "
                      f"window; the termination fallback was not taken "
                      f"({outcome}): {why}")

    def _close_confirmed(self, before):
        """True when the foreground is no longer ``before``'s process.

        Confirmation is at the process level because the kind's close is
        at the application level: the same creation-identified process
        still owning the foreground is the window that did not close,
        whatever its title now says.
        """
        target = (before["pid"], before["identity"])
        for attempt in range(CLOSE_CONFIRM_ATTEMPTS):
            if attempt:
                self._sleep(CLOSE_CONFIRM_INTERVAL)
            after = osal.foreground_window_process()
            if after is None:
                return True
            if (after.get("pid"), after.get("identity")) != target:
                return True
        return False


def _step(record, name, ok, detail=""):
    record["steps"].append({"step": name, "ok": bool(ok),
                            "detail": str(detail)})


def _bind_checkpoint(record, hand, checkpoint, clock):
    """Capture one checkpoint frame and bind it to the record.

    ``(True, "")`` when the frame is bound. A frame that cannot be taken,
    or taken but not fingerprinted, binds nothing and returns the reason:
    the caller turns that into the screenshot verdict rather than letting
    a checkpoint exist in the record with no evidence behind it.
    """
    path, detail = hand.screenshot()
    if path is None:
        return False, (f"checkpoint {checkpoint}: no frame captured "
                       f"({detail})")
    try:
        digest = capture_hand.frame_fingerprint(path)
    except capture_hand.HandError as exc:
        return False, f"checkpoint {checkpoint}: {exc}"
    record["screenshots"].append({
        "checkpoint": checkpoint, "path": path, "fingerprint": digest,
        "captured_at": float(clock())})
    return True, ""


def run_gui_task(plan, *, hand=None, clock=None):
    """Run one parsed GUI task and return its discharge record.

    Operational refusals are verdicts on the record, never exceptions:
    the record is the evidence, and a caller (the mission adapter, the
    registry handler, a battery filing) reads the verdict from it. The
    record's ``input`` list names every input gesture actually sent, in
    order, so "no input was sent" is a checkable property of the record
    rather than a claim about the code path.
    """
    hand = hand if hand is not None else OsalGuiHand()
    clock = clock or time.time
    record = {
        "schema": DISCHARGE_SCHEMA,
        "kind": GUI_TASK_ACTION,
        "app": plan["app"],
        "save_as": plan["save_as"],
        "steps": [],
        "screenshots": [],
        "input": [],
        "verdict": None,
        "detail": "",
        "started_at": float(clock()),
        "finished_at": None,
    }

    def discharge(verdict, detail):
        record["verdict"] = verdict
        record["detail"] = str(detail)
        record["finished_at"] = float(clock())
        return record

    def focus_guard(step_name):
        """Evidence the foreground before one input step.

        The check itself is a step on the record, pass or fail, so a
        battery filing reads the proof rather than trusting the path:
        on a pass the foreground was the creation-identified target at
        that moment; on a failure the caller discharges the focus
        verdict and the step's gesture is never sent.
        """
        ok, detail = hand.focus_check()
        _step(record, "focus", ok,
              detail or f"foreground confirmed as the target before "
                        f"the {step_name} step")
        return ok, detail

    app = plan["app"]
    if app not in APP_ALLOWLIST:
        _step(record, "launch", False,
              f"app {app!r} is not in the declared launch allowlist")
        return discharge(
            VERDICT_APP_NOT_DECLARED,
            f"app {app!r} is not in the declared launch allowlist; "
            f"declared: {sorted(APP_ALLOWLIST)}")

    output, detail = hand.launch(app)
    if output is None:
        _step(record, "launch", False, detail)
        return discharge(VERDICT_LAUNCH_FAILED, detail)
    _step(record, "launch", True, detail)

    fields, detail = hand.locate(app)
    if fields is None:
        _step(record, "locate", False, detail)
        return discharge(VERDICT_APP_NOT_LOCATED, detail)
    _step(record, "locate", True,
          f"foreground is {fields.get('foreground_app')!r} "
          f"({fields.get('window_title')!r})")

    bound, why = _bind_checkpoint(record, hand, CHECKPOINT_AFTER_OPEN, clock)
    if not bound:
        return discharge(VERDICT_SCREENSHOT_UNAVAILABLE, why)

    if "type" in plan["steps"]:
        ok, detail = focus_guard("type")
        if not ok:
            return discharge(VERDICT_FOCUS_NOT_ON_TARGET, detail)
        ok, detail = hand.type_text(plan["text"])
        record["input"].append({"kind": "type", "ok": bool(ok)})
        _step(record, "type", ok, detail)
        if not ok:
            return discharge(VERDICT_INPUT_REFUSED, detail)
        bound, why = _bind_checkpoint(record, hand, CHECKPOINT_AFTER_TYPE,
                                      clock)
        if not bound:
            return discharge(VERDICT_SCREENSHOT_UNAVAILABLE, why)

    if "save" in plan["steps"]:
        ok, detail = focus_guard("save")
        if not ok:
            return discharge(VERDICT_FOCUS_NOT_ON_TARGET, detail)
        ok, detail = hand.save_as(plan["save_as"])
        record["input"].append({"kind": "save_as", "ok": bool(ok)})
        _step(record, "save", ok, detail)
        if not ok:
            return discharge(VERDICT_SAVE_FAILED, detail)

    if "close" in plan["steps"]:
        fields, detail = hand.locate(app)
        if fields is None:
            _step(record, "locate", False, detail)
            return discharge(VERDICT_APP_NOT_LOCATED, detail)
        ok, detail = focus_guard("close")
        if not ok:
            return discharge(VERDICT_FOCUS_NOT_ON_TARGET, detail)
        ok, detail = hand.close_app()
        record["input"].append({"kind": "close", "ok": bool(ok)})
        _step(record, "close", ok, detail)
        if not ok:
            return discharge(VERDICT_INPUT_REFUSED, detail)
        fields, _ = hand.locate(app)
        closed = fields is None
        bound, why = _bind_checkpoint(record, hand, CHECKPOINT_AFTER_CLOSE,
                                      clock)
        if not bound:
            return discharge(VERDICT_SCREENSHOT_UNAVAILABLE, why)
        if not closed:
            return discharge(
                VERDICT_CLOSE_UNCONFIRMED,
                f"app {app!r} is still in the foreground after the close "
                f"gesture; the close did not land")
    return discharge(VERDICT_COMPLETED, "gui task completed and verified")


def gui_task_execute(mission, *, hand=None, clock=None):
    """The mission execute-tier for one ``gui_task`` mission.

    Returns the evidence a :class:`MissionExecutor` receipt carries: the
    discharge record itself, under ``discharge``, so a filing reads the
    checkpoint screenshots from the receipt rather than from a second
    store. A run that discharges under a refusal verdict raises
    :class:`GuiTaskRefused` -- the executor parks the mission and the
    receipt's detail names the verdict -- with the record attached, so
    the refusal path keeps the evidence the run did produce.
    """
    if not isinstance(mission, dict) or mission.get("action") != GUI_TASK_ACTION:
        raise MissionRefused(
            f"gui_task_execute runs only {GUI_TASK_ACTION!r} missions, got "
            f"{mission.get('action') if isinstance(mission, dict) else mission!r}")
    plan = parse_gui_task(mission.get("params") or {})
    record = run_gui_task(plan, hand=hand, clock=clock)
    if record["verdict"] != VERDICT_COMPLETED:
        raise GuiTaskRefused(
            f"{record['verdict']}: {record['detail']}", record=record)
    return {"discharge": record}
