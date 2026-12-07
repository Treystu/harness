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

**The save is verified on disk, never on the gesture.** The battery's
T3 leg is the counterexample, twice over. First the gesture lied: on
Windows 11's modern Notepad the save gesture returned ok and no file
persisted. Then the diagnosis found the mechanism (WA's ruling request
on #995): the Save As dialog exists but is not foreground -- it is a
separate window of the same process, never focus-bound, so the path
keystrokes and Enter landed in the document window instead. Process
evidence alone cannot tell the dialog from the document behind it, so
the save path binds the dialog as a *window*: after the save gesture
opens it, the runner locates the dialog by its window evidence (the
owning process's identity triple, joined to the dialog's declared
title and window class), focus-checks it as the input target -- the
foreground window must *be* the dialog -- and only then types the
filename, one character at a time (the WinUI per-character discipline,
applied explicitly because the dialog's own window need not identify
as a per-character target). A dialog that cannot be bound discharges
under :data:`VERDICT_SAVE_DIALOG_NOT_BOUND` with zero filename input.
The commit is its own evidenced act, separate from the typing: battery
run #4 bound the dialog, typed the path into it and pressed Enter --
every act reported ok -- and still no file persisted, so Enter alone
is no longer the commit. The commit activates the bound dialog's own
Save control, located by evidence in the dialog's child controls and
clicked at its evidenced rectangle; a Save control that cannot be
evidenced discharges under :data:`VERDICT_SAVE_COMMIT_UNAVAILABLE`
with zero commit input, and Enter survives only as the fallback after
an evidenced Save activation that did not persist. And the step
discharges ok only when the file is verified on disk at the
dispatch-specified path -- contents compared against the typed text
when the task typed any -- because a gesture's acceptance is evidence
the input was sent, never that a file exists.

**The re-bind keys on the typed filename, not on geometry.** The
commit paths re-bind the dialog before sending anything, and the
re-bind must prove the fresh dialog is the window the filename was
typed into (hardening item 1). Full window identity was the first
form of that proof, but its only per-window component is the screen
rectangle -- the window record carries no handle, and its identity
field is the owning *process's* creation token, shared by every
window the process owns -- and a rectangle is a momentary geometry
read, not an identity: battery #8's T3 leg bound the dialog, typed
the filename and passed the commit re-bind, and the Enter fallback's
re-bind then refused because the dialog's recorded identity had
changed across the Save activation, with two save dialogs of the one
fresh process on screen at very different rectangles (a compact
dialog and a full-size one). This build's save UI changes its window
geometry -- and presents its successor window -- across the flow's
own acts, so geometry cannot carry the sameness proof across the
seconds the flow takes. The evidence that does survive is the typed
filename itself, sitting in the dialog's filename field. So a
re-bind whose full identity differs accepts the fresh dialog only
when that dialog's filename field evidences the filename this hand
typed -- the field's text is the full typed path, because the path
is what names the save: a field holding the file name alone
evidences the name but not the folder, and two dialogs of the one
process can hold the same name for different folders, so a
name-only field cannot tell the bound dialog's continuation from
a twin and evidences nothing; a dialog whose field holds anything
else -- or cannot be read -- is refused exactly as before.
The discrimination is the property itself: the commit goes only to
a dialog carrying this dispatch's filename, never to a window the
filename was not typed into or carried into.
A gesture that reports ok with no persisted file discharges under
:data:`VERDICT_SAVE_NOT_PERSISTED`, the named form of the
ok-but-not-persisted false positive.

The runner talks to the machine through a **hand** -- a small protocol of
twelve methods -- because the gestures are the platform's and the policy is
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

#: The save dialog could not be bound as the input target: after the
#: save gesture, no visible window is the target process's save dialog
#: (declared title and window class, joined to the owner's identity
#: evidence), or the dialog could not be brought to the foreground and
#: evidenced there. The battery's T3 mechanism -- the dialog exists but
#: is not foreground, so filename keystrokes land in the document
#: window. When this is the verdict, zero filename input was sent.
VERDICT_SAVE_DIALOG_NOT_BOUND = "gui_save_dialog_not_bound"

#: The save gesture reported success but the file is not on disk at the
#: dispatch-specified path afterwards -- or is there with contents that
#: are not the typed text. The ok-but-not-persisted false positive the
#: battery's T3 leg evidenced on modern Notepad: the gesture's ok is
#: evidence the input was sent, never that a file exists, so the step
#: discharges ok only on file-on-disk verification, and a save that did
#: not persist discharges here rather than as a completion.
VERDICT_SAVE_NOT_PERSISTED = "gui_save_not_persisted"

#: The save commit could not be evidenced: after the filename was
#: typed into the bound dialog, no control of that dialog could be
#: located by evidence as its Save control (declared title and class,
#: joined to the bound dialog's window and owner identity), so no
#: commit input was sent at all. A click aimed anywhere else -- a
#: guessed coordinate, a control of another window -- is the blind
#: input this verdict exists to refuse. When this is the verdict, the
#: filename was typed into an evidenced dialog and nothing else was
#: sent: no click, and no Enter fallback either, because Enter into a
#: dialog whose own controls cannot be evidenced is the run #4
#: gesture repeated blind.
VERDICT_SAVE_COMMIT_UNAVAILABLE = "gui_save_commit_unavailable"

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

#: How the production hand evidences the save dialog and verifies the
#: saved file. The dialog poll is the close window's shape (a dialog
#: that is coming appears at once); the verify window is longer,
#: because the check is a filesystem flush landing after the dialog
#: closes, on a machine whose load the driver does not control -- five
#: seconds of patience before the run names a save unpersisted.
SAVE_DIALOG_ATTEMPTS = 10
SAVE_DIALOG_INTERVAL = 0.1
SAVE_VERIFY_ATTEMPTS = 20
SAVE_VERIFY_INTERVAL = 0.25

#: The save dialog's declared window vocabulary. The title is the strong
#: signal -- an application's document window is never titled exactly
#: this -- and the classes are the two the platform's dialogs arrive in:
#: ``#32770``, the Win32 common-dialog class every Windows file dialog
#: has carried for decades, and the WinUI 3 desktop window class, for a
#: save experience hosted in the application's own window class. The
#: set grows only by live evidence: a dialog that arrives in a class
#: nobody has evidenced is not bound on a guess, it discharges under
#: the not-bound verdict and the battery filing names the class it
#: actually saw.
#: System processes that host file pickers on behalf of applications.
#: Modern Notepad (and other WinUI 3 / UWP apps) do not own their save
#: dialog -- the dialog is hosted by the shell / a system process, so
#: its owning process is not the target application. A dialog owned by
#: one of these hosts is a system-hosted picker; the compensating
#: identity proof is that the target process was bound (located) before
#: the save gesture was sent, and the dialog appeared within the save-
#: dialog poll window in response. Title and class alone are never
#: enough -- the owner must be a verified system host, or the target
#: itself.
SYSTEM_PICKER_HOSTS = frozenset({
    "explorer.exe", "shellexperiencehost.exe", "dllhost.exe",
    "runtimebroker.exe", "applicationframehost.exe", "systemsettings.exe",
    "fileexplorer.exe", "openwith.exe", "pickerhost.exe",
    "searchhost.exe", "startmenuexperiencehost.exe", "textinputhost.exe",
    "sihost.exe", "taskhostw.exe", "systemhost.exe", "pickerhost.exe"})

#: Sentinel returned by :meth:`OsalGuiHand._snapshot_system_save_dialogs`
#: when the window enumeration is unusable (it returned ``None``, raised,
#: or was not a list/tuple). It is a *distinct* state from ``None`` (no
#: snapshot taken) and from a :class:`frozenset` (a snapshot that was
#: actually taken and is readable). Any non-:class:`frozenset` snapshot
#: is unusable and makes the system-hosted branch refuse: missing,
#: ambiguous or unreadable evidence never admits a candidate. Only a
#: snapshot that was actually taken and is readable can exclude one.
UNUSABLE_SNAPSHOT = object()
_UNUSABLE_SNAPSHOT = UNUSABLE_SNAPSHOT
ENUMERATION_FAILED = UNUSABLE_SNAPSHOT
UNUSABLE = UNUSABLE_SNAPSHOT


def _is_system_picker_host(window):
    """True when ``window``'s owner is a known system-hosted picker host.

    The image name is the check: it must appear (with or without the
    ``.exe`` suffix) in :data:`SYSTEM_PICKER_HOSTS`. A window with no
    readable owner evidences nothing and returns False: unprovable is
    not system-hosted. The image path is not consulted -- the
    compensating proof for a system-hosted picker is the target being
    bound before the gesture plus the owner being a verified system
    host, not a path heuristic.
    """
    if not isinstance(window, dict):
        return False
    image = str(window.get("image") or "").strip().casefold()
    if not image:
        return False
    # Accept both "explorer.exe" and "explorer" (with or without
    # the extension) so the check is robust to how the test or the
    # live evidence spells the image name.
    if image in SYSTEM_PICKER_HOSTS:
        return True
    if image + ".exe" in SYSTEM_PICKER_HOSTS:
        return True
    return False


SAVE_DIALOG_TITLES = frozenset({"save as"})
SAVE_DIALOG_WINDOW_CLASSES = frozenset(
    {"#32770", "WinUIDesktopWin32WindowClass"})

#: The save dialog's Save control, declared the same way: the title is
#: the control's own text and the class is the standard push-button
#: class a Win32 common dialog's controls arrive in. The set grows
#: only by live evidence, like the dialog vocabulary above: a Save
#: control that arrives in a class nobody has evidenced is not
#: clicked on a guess, it discharges under the commit-unavailable
#: verdict and the battery filing names the class it actually saw.
SAVE_CONTROL_TITLES = frozenset({"save"})
SAVE_CONTROL_WINDOW_CLASSES = frozenset({"Button"})

#: The save dialog's filename field, declared the same way: the
#: classes the field arrives in -- a plain edit control, and the
#: combo box the classic dialog's filename field is hosted in. The
#: set grows only by live evidence, like the vocabularies above: a
#: filename field that arrives in a class nobody has evidenced
#: evidences nothing, and a re-bind that needed it refuses.
SAVE_FILENAME_FIELD_CLASSES = frozenset({"Edit", "ComboBox"})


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
        # The save dialog save_dialog_check() bound, as its window
        # record. commit_save_dialog() reads it: the Save control it
        # clicks must be a control of *this* window, evidenced against
        # this record, not of any window that happens to be open.
        self._save_dialog = None
        # Snapshot of system-hosted Save As dialogs that existed BEFORE
        # the save gesture (open_save_dialog). Used by
        # _locate_save_dialog to refuse a pre-existing unrelated
        # system-hosted Save As that was not produced by this save
        # operation: the compensating proof for a system-hosted picker
        # is that the dialog appeared after the gesture, not that it
        # was already on screen. None means no snapshot was taken;
        # with no snapshot the system-hosted branch is refused
        # (fail closed on missing evidence).
        self._pre_save_system_dialogs = None
        # The filename type_save_filename() last typed in full, or
        # None when this hand has typed none (or its last typing was
        # refused part-way). The re-bind reads it: a fresh dialog
        # whose window identity differs from the bound dialog's is
        # accepted as the bound dialog's continuation only when its
        # filename field evidences this exact filename -- the
        # property the identity join was proxying, read directly.
        self._typed_filename = None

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
            # A new locate() starts a new task: discard any stale snapshot
            # of pre-existing system-hosted dialogs from a prior run.
            # (No snapshot => system-hosted branch refused until
            # open_save_dialog takes a fresh one.)
            self._pre_save_system_dialogs = None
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

    def open_save_dialog(self):
        """``(ok, detail)``: the save gesture that opens the dialog.

        Ctrl+S, and nothing else: opening the dialog and typing into it
        are separate acts with an evidence check between them, because
        the battery's T3 mechanism lives exactly in that gap -- the
        dialog opens as a separate window that does not hold the
        foreground, and input sent on the assumption that it does lands
        in the document window.
        """
        # Snapshot the system-hosted Save As dialogs that already exist
        # before the gesture, so _locate_save_dialog can refuse a
        # pre-existing unrelated one (Codex P1: a pre-existing
        # system-hosted Save As must not bind as this operation's
        # dialog). The snapshot is taken at the osal boundary, before
        # the gesture lands, so a dialog that appears in response to
        # Ctrl+S is never in it.
        self._pre_save_system_dialogs = self._snapshot_system_save_dialogs()
        ok, detail = osal.send_input("key", value="ctrl+s")
        if not ok:
            return False, f"save gesture refused at 'key': {detail}"
        return True, ""

    def save_dialog_check(self):
        """``(ok, detail)``: the save dialog, bound as the input target.

        The dialog is located by its window evidence: a visible window
        whose title and class are the declared save-dialog vocabulary
        (:data:`SAVE_DIALOG_TITLES`, :data:`SAVE_DIALOG_WINDOW_CLASSES`)
        and whose owning process is the creation-identified target
        locate() bound -- the triple joined to the window, because the
        process alone owns the document window too. A located dialog
        that does not hold the foreground is focused by its exact
        title, and the check passes only when the foreground window
        then *is* the dialog, re-evidenced after the focus. No dialog,
        a dialog owned by a different process, or a foreground that
        will not become the dialog all refuse: the runner sends no
        filename input on a refusal, so the only way a path is typed is
        into a foreground proven to be the target's save dialog.
        """
        target = self._target
        if target is None:
            return False, ("the target process was never identified by "
                           "evidence, so its save dialog cannot be "
                           "bound")
        dialog = None
        why = "no save dialog appeared in the window enumeration"
        for attempt in range(SAVE_DIALOG_ATTEMPTS):
            if attempt:
                self._sleep(SAVE_DIALOG_INTERVAL)
            dialog, why = self._locate_save_dialog(target)
            if dialog is not None:
                break
        if dialog is None:
            return False, why
        if self._foreground_is_dialog(dialog):
            self._save_dialog = dialog
            return True, ""
        ok, detail = osal.send_input("focus", target=dialog["title"])
        if not ok:
            return False, (f"the save dialog {dialog['title']!r} was "
                           f"located but could not be focused: {detail}")
        for attempt in range(SAVE_DIALOG_ATTEMPTS):
            if attempt:
                self._sleep(SAVE_DIALOG_INTERVAL)
            if self._foreground_is_dialog(dialog):
                self._save_dialog = dialog
                return True, ""
        return False, (f"the save dialog {dialog['title']!r} was "
                       f"focused by title but the foreground window "
                       f"could not be evidenced as the dialog "
                       f"afterwards")

    def _snapshot_system_save_dialogs(self):
        """Capture the keys of system-hosted Save As dialogs currently
        visible, so a pre-existing unrelated one can be refused later.

        Returns a :class:`frozenset` of identity keys on success (an
        empty frozenset means "enumerated successfully, none present"),
        or :data:`UNUSABLE_SNAPSHOT` when the enumeration is unusable
        (it returned ``None``, raised, or was not a list/tuple). The
        unusable case is a *distinct* state, not an empty baseline: it
        makes the system-hosted branch refuse rather than compare
        against nothing.
        """
        try:
            windows = osal.visible_windows()
        except Exception:
            return UNUSABLE_SNAPSHOT
        if windows is None or not isinstance(windows, (list, tuple)):
            return UNUSABLE_SNAPSHOT
        keys = set()
        for window in windows:
            if not isinstance(window, dict):
                continue
            if (str(window.get("title") or "").strip().casefold()
                    not in SAVE_DIALOG_TITLES):
                continue
            if window.get("window_class") not in SAVE_DIALOG_WINDOW_CLASSES:
                continue
            if not _is_system_picker_host(window):
                continue
            keys.add(self._system_dialog_key(window))
        return frozenset(keys)

    def _system_dialog_key(self, window):
        """A hashable identity key for a system-hosted Save As dialog."""
        return (str(window.get("title") or "").strip().casefold(),
                window.get("window_class"),
                window.get("pid"),
                window.get("identity"))

    def _is_preexisting_system_dialog(self, window):
        """True when ``window`` was already visible before the save
        gesture (i.e. it is a pre-existing unrelated system-hosted
        Save As, not one produced by this operation).

        Fail closed: ``None`` (no snapshot taken) and
        :data:`UNUSABLE_SNAPSHOT` (enumeration failed / ambiguous /
        unreadable) are both *unusable* snapshots, distinct states, and
        both make this return ``True`` so the system-hosted branch
        refuses rather than admits on missing evidence. Only a
        :class:`frozenset` that was actually produced by a successful
        enumeration can exclude a candidate.
        """
        snapshot = self._pre_save_system_dialogs
        if not isinstance(snapshot, frozenset):
            return True
        return (self._system_dialog_key(window)
                in snapshot)

    def _locate_save_dialog(self, target):
        """``(dialog, detail)``: the target's save dialog, if visible.

        One enumeration pass. A candidate must match on all three
        evidences -- declared title, declared class, and an owning
        process that is either the bound target (the process-owned
        case, the original triple) or a known system-hosted picker
        host (the compensating proof: the target was bound before the
        gesture, and the owner is a verified system host, not an
        arbitrary process) -- because each alone binds the wrong
        window: the title is shared by any application's save dialog,
        the class by every dialog the target opens, and the process
        owns the document window as well. A dialog owned by neither
        the target nor a known system host is refused, because that
        is title-only binding, which the identity discipline forbids.
        When several candidates match on all three (duplicate dialogs
        of the one process), the bound one is the one holding the
        foreground, discriminated by its full window identity; a
        foreground read that cannot discriminate refuses the bind
        rather than guess.
        """
        windows = osal.visible_windows()
        if windows is None:
            return None, ("the platform cannot enumerate windows, so "
                          "the save dialog cannot be located by "
                          "evidence")
        candidates = []
        saw_preexisting = False
        for window in windows:
            if (str(window.get("title") or "").strip().casefold()
                    not in SAVE_DIALOG_TITLES):
                continue
            if window.get("window_class") not in SAVE_DIALOG_WINDOW_CLASSES:
                continue
            # Owner check: the dialog is owned by the target process
            # (the process-owned case, the original triple) OR by a
            # known system-hosted picker host (the compensating proof:
            # the target was bound before the gesture, and the owner is
            # a verified system host, not an arbitrary process). Title
            # and class alone never bind -- an owner that is neither the
            # target nor a known system host is refused, because that
            # is title-only binding, which the identity discipline
            # forbids.
            window_owner = (window.get("pid"), window.get("identity"))
            target_owner = (target.get("pid"), target.get("identity"))
            if window_owner == target_owner:
                pass  # process-owned dialog: the original triple
            elif (_is_system_picker_host(window) and target is not None):
                # System-hosted picker: compensating proof is the
                # target bound before the gesture plus a snapshot that
                # was actually taken and is readable. Missing,
                # ambiguous or unreadable evidence refuses (it never
                # admits); a readable snapshot excludes only candidates
                # that were already on screen before the gesture.
                snapshot = self._pre_save_system_dialogs
                if not isinstance(snapshot, frozenset):
                    return None, ("the save dialog is a system-hosted "
                                  "picker, but its pre-gesture "
                                  "snapshot is unusable (missing, "
                                  "ambiguous, or unreadable), so the "
                                  "system-hosted branch refuses")
                if self._system_dialog_key(window) in snapshot:
                    # Pre-existing unrelated system-hosted Save As:
                    # refuse this candidate (do not bind it).
                    saw_preexisting = True
                    continue
                pass  # system-hosted picker: compensating proof
            else:
                continue
            candidates.append(window)
        if not candidates and saw_preexisting:
            return None, ("no visible window can be bound: every "
                          "system-hosted candidate was a pre-existing "
                          "unrelated Save As already on screen before "
                          "the gesture")
        if len(candidates) == 1:
            return candidates[0], ""
        if len(candidates) > 1:
            # Duplicate dialogs of the one process (a prior save left
            # open, a second document's dialog) share every evidence
            # above; the one that is bound is the one holding the
            # foreground, told apart by its full window identity,
            # rectangle included. If the foreground read cannot
            # discriminate, the bind refuses rather than guess.
            foreground = osal.foreground_window()
            if foreground is not None:
                joined = [window for window in candidates
                          if self._window_is(window, foreground)]
                if len(joined) == 1:
                    return joined[0], ""
            return None, (f"{len(candidates)} visible windows match "
                          f"the target {target.get('image')!r}'s save "
                          f"dialog on title, class, and process, and "
                          f"the foreground window's identity does not "
                          f"discriminate between them, so no one of "
                          f"them can be bound by evidence")
        return None, (f"no visible window is the target "
                      f"{target.get('image')!r}'s save dialog (declared "
                      f"titles {sorted(SAVE_DIALOG_TITLES)}, classes "
                      f"{sorted(SAVE_DIALOG_WINDOW_CLASSES)}, owner the "
                      f"bound target or a known system-hosted picker "
                      f"host)")

    @staticmethod
    def _window_is(window, other):
        """True when two window records are one window, by full identity.

        Title, class, and the owning process's (pid, identity) -- plus
        the screen rectangle, which is a required part of the join, not
        an optional refinement: two dialogs of one process can share
        everything else, and where they sit is the evidence that tells
        them apart. A record whose rectangle is missing or malformed
        cannot satisfy the join at all (hardening item 2): treating
        the missing rectangle as a wildcard let an unrectangled read
        "match" any of several twins, which is the ambiguity the join
        exists to refuse. Callers that must discriminate count the
        matches and fail closed when the count is not one; a caller
        comparing a fresh read against a bound record reads a missing
        rectangle as *not the same window*, and refuses on that.
        """
        if (str(window.get("title") or "").strip().casefold()
                != str(other.get("title") or "").strip().casefold()):
            return False
        if window.get("window_class") != other.get("window_class"):
            return False
        if (window.get("pid"), window.get("identity")) != (
                other.get("pid"), other.get("identity")):
            return False
        rect, other_rect = window.get("rect"), other.get("rect")
        if not (isinstance(rect, list) and len(rect) == 4):
            return False
        if not (isinstance(other_rect, list) and len(other_rect) == 4):
            return False
        return rect == other_rect

    def _foreground_is_dialog(self, dialog):
        """True when the foreground window is ``dialog``, re-evidenced.

        The comparison is the located dialog's own full window
        identity (:meth:`_window_is`): title, class, the owning
        process's (pid, identity), and the rectangle when both reads
        carry one must all match the foreground window's fresh read.
        """
        current = osal.foreground_window()
        if current is None:
            return False
        return self._window_is(dialog, current)

    def _rebind_save_dialog(self, previous):
        """``(ok, detail)``: re-bind the dialog, preserving its identity.

        A fresh :meth:`save_dialog_check` locates the dialog again --
        but a locate that lands on a *different* window than the one
        that was bound (a duplicate dialog of the same process, told
        apart only by its full identity) is not a re-bind of the bound
        dialog, and input committed against it would go to a window
        the filename was never typed into. When a dialog was already
        bound (``previous`` is not ``None``), the fresh bind must be
        that same window, or the re-bind refuses (hardening item 1).
        The first bind passes ``None``: there is no identity to
        preserve yet.

        Sameness has two evidenced forms. The first is full window
        identity (:meth:`_window_is`) -- the same window, unchanged.
        The second exists because the first is not always available
        for the genuinely-same save: the identity's only per-window
        component is the screen rectangle, a momentary geometry read,
        and this platform's save UI changes its geometry -- and
        presents a full-size successor window -- across the flow's
        own acts (battery #8: the commit re-bind passed, the Enter
        fallback's re-bind found the identity changed, two dialogs of
        the one process at very different rectangles). So when the
        full identity differs, the fresh dialog is still the bound
        dialog's continuation when its filename field evidences the
        filename this hand typed into the bound dialog
        (:meth:`_dialog_carries_typed_filename`): the application
        carried the dispatch's filename into the window now
        foreground, and that filename is the discrimination the
        identity join was proxying -- a dialog carrying a different
        filename, or none that can be read, is refused exactly as a
        twin was. A hand that typed no filename holds no such
        evidence and gets no second form: identity or refusal.

        A refusal adopts nothing: the locate inside the check has
        already set the hand's bound dialog to the fresh window by
        the time the comparison runs, so a refused re-bind restores
        the previously bound dialog before returning. Otherwise the
        hand would be left bound to the very window it just refused
        -- and a later re-bind would compare that window against
        itself, find the identity equal, and commit into it.
        """
        ok, detail = self.save_dialog_check()
        if not ok:
            return False, detail
        if previous is None or self._window_is(
                previous, self._save_dialog):
            return True, ""
        if self._dialog_carries_typed_filename(self._save_dialog):
            return True, ""
        self._save_dialog = previous
        detail = ("the save dialog located by the re-bind is "
                  "not the dialog that was bound before: its "
                  "full window identity differs from the "
                  "bound dialog's, so no commit is sent "
                  "against a window the filename was not "
                  "typed into")
        if self._typed_filename is not None:
            detail += ("; and its filename field does not "
                       "evidence the filename that was typed "
                       "into the bound dialog")
        return False, detail

    def _dialog_carries_typed_filename(self, dialog):
        """True when ``dialog``'s filename field holds the typed filename.

        The child enumeration of the fresh dialog is the evidence:
        a visible, enabled control of a declared filename-field
        class (:data:`SAVE_FILENAME_FIELD_CLASSES`), owned by this
        dialog (its title and class, and its process's (pid,
        identity)), whose text is the filename this hand typed --
        the full typed path. The path is the evidence, not the
        name alone: a dialog that has taken over the save shows
        the path it will save to, and a field holding only the
        file name cannot distinguish this save from a twin
        dialog of the same process holding the same name for a
        different folder, so a name-only field evidences nothing
        and the re-bind refuses (the same-basename twin case,
        #995). The comparison is casefolded and separator-
        normalised, like every title comparison in this module.
        An enumeration that cannot be read -- it returns ``None``,
        it raises, or the field's own text read comes back empty,
        as a native text read of another process's edit control
        does -- a field in no declared class, or a field holding
        any other text evidences nothing, and this returns False:
        the caller refuses the re-bind, so an unreadable field
        fails closed exactly as an unevidenced Save control does.
        Read-only: enumerations are evidence, never input.
        """
        typed = self._typed_filename
        if not typed:
            return False
        try:
            controls = osal.child_controls(dialog)
        except Exception:
            # An enumeration that raises is an enumeration that
            # cannot be read: it evidences nothing, and the refusal
            # it lands in is the named one, not an exception out of
            # the commit path (which is read-only up to this point,
            # so no commit input has been sent either way).
            return False
        if controls is None:
            return False
        wanted = typed.strip().replace("/", "\\").casefold()
        for control in controls:
            if (control.get("window_class")
                    not in SAVE_FILENAME_FIELD_CLASSES):
                continue
            if control.get("visible") is not True or (
                    control.get("enabled") is not True):
                # A hidden or disabled field's text is not the
                # dialog's live filename evidence, and a control
                # whose state the enumeration did not record is
                # not evidenced either (the item 5 discipline).
                continue
            if (control.get("owner_title"),
                    control.get("owner_window_class")) != (
                    dialog.get("title"), dialog.get("window_class")):
                continue
            if (control.get("pid"), control.get("identity")) != (
                    dialog.get("pid"), dialog.get("identity")):
                continue
            text = (str(control.get("title") or "").strip()
                    .replace("/", "\\").casefold())
            if text and text == wanted:
                return True
        return False

    def type_save_filename(self, path):
        """``(ok, detail)``: type the save filename into the bound dialog.

        The file name goes in one character at a time, with the osal
        per-character pause between characters: the WinUI discipline,
        applied explicitly here because the save dialog's own window
        need not identify as a per-character target even when the
        application behind it does, and a batch-typed path is an input
        the modern dialog has already mishandled once. Typing only:
        the commit is a separate act (:meth:`commit_save_dialog`),
        because battery run #4 proved the two fail independently --
        the filename reached the dialog and Enter reported ok, and no
        file persisted -- so the record names them separately and the
        commit that replaces Enter is the dialog's own Save control.
        Only ever called after :meth:`save_dialog_check` has bound the
        dialog as the foreground, so the keystrokes' destination is an
        evidenced fact, not the gesture's hope. A filename typed in
        full is remembered on the hand (``_typed_filename``): it is
        the evidence the re-bind keys on when the dialog's window
        identity does not survive to the commit. A typing refused
        part-way remembers nothing -- the field does not hold the
        full filename, so it cannot evidence a continuation.
        """
        self._typed_filename = None
        for index, character in enumerate(path):
            if index:
                self._sleep(osal.TYPE_TEXT_PER_CHARACTER_DELAY)
            ok, detail = osal.send_input("type", value=character)
            if not ok:
                return False, (f"save gesture refused at 'type' "
                               f"(filename character {index}): {detail}")
        self._typed_filename = path
        return True, ""

    def commit_save_dialog(self):
        """``(outcome, detail)``: commit the save via the dialog's Save control.

        The commit is the evidenced activation of the bound dialog's
        own Save control: the control is located in the bound dialog's
        child enumeration by its declared vocabulary
        (:data:`SAVE_CONTROL_TITLES`, :data:`SAVE_CONTROL_WINDOW_CLASSES`)
        joined to the bound dialog's window (owner title and class) and
        its owning process's (pid, identity), and it is clicked through
        the osal bounded-target primitive at the control's evidenced
        rectangle in the dialog's client coordinates -- never by a
        coordinate this hand chose. Before any of that, the foreground
        is re-evidenced as the bound dialog (a fresh
        :meth:`_rebind_save_dialog`, which also proves the re-bind is
        the bound dialog -- the same window by full identity, or its
        continuation evidenced by the typed filename it carries),
        because the dialog bound before typing is not proof of the
        dialog that is foreground now. The bounded target carries the
        bound dialog's owning process (pid, identity) as its owner,
        and the osal primitive refuses the click when the window it
        resolves is owned by anything else (hardening item 3).

        Three outcomes, in the shape :meth:`launch` already uses:
        ``True`` -- the evidenced control was clicked; whether the
        save persisted is :meth:`verify_saved`'s fact, not this act's.
        ``False`` -- the click was sent for and refused by the input
        backend. ``None`` -- the Save control could not be evidenced,
        so *no commit input was sent at all*: no click, and the caller
        sends no Enter fallback on this outcome either. ``None`` is
        the commit-unavailable discharge, and it is a read-only path:
        window enumerations are evidence, not input.
        """
        dialog = self._save_dialog
        if dialog is None:
            return None, ("the save dialog was never bound by evidence, "
                          "so its Save control cannot be located")
        ok, detail = self._rebind_save_dialog(dialog)
        if not ok:
            return None, (f"the save dialog could not be re-bound by "
                          f"evidence before the commit: {detail}")
        dialog = self._save_dialog
        control, why = self._locate_save_control(dialog)
        if control is None:
            return None, why
        target = {"schema": osal.BOUNDED_TARGET_SCHEMA,
                  "window": dialog["title"], "rect": control["rect"],
                  "space": "client-physical",
                  "owner_pid": dialog.get("pid"),
                  "owner_identity": dialog.get("identity")}
        ok, detail = osal.send_input("click", target=target)
        if not ok:
            return False, f"save commit refused at 'click': {detail}"
        return True, ""

    def _locate_save_control(self, dialog):
        """``(control, detail)``: the bound dialog's Save control, if evidenced.

        One child-control enumeration of the bound dialog. A candidate
                must match on all of its evidences -- declared title,
        declared class, an owner window that is the bound dialog (title and
        class), and an owning process whose (pid, identity) is the
        bound dialog's owner's (the target for a process-owned dialog,
        or a system host for a system-hosted picker) -- because each
        alone clicks the wrong thing:
        the title is shared by every Save button on the screen, the
        class by every button, and the owner join is what makes the
        control *this dialog's*. The enumeration itself is joined to
        the bound dialog's full window identity, so a duplicate
        same-title dialog cannot void it. The title comparison is
        accelerator-insensitive: a Win32 control's title carries its
        keyboard accelerator as an ampersand marker (the live Save
        button's title is "&Save"), and the marker is punctuation in
        the evidence, not part of the control's name -- markers are
        stripped before the casefold comparison against the declared
        vocabulary.
        """
        controls = osal.child_controls(dialog)
        if controls is None:
            return None, (f"the save dialog {dialog['title']!r}'s "
                          f"controls could not be enumerated by "
                          f"evidence, so its Save control cannot be "
                          f"located")
        for control in controls:
            if (str(control.get("title") or "").replace("&", "")
                    .strip().casefold()
                    not in SAVE_CONTROL_TITLES):
                continue
            if control.get("window_class") not in SAVE_CONTROL_WINDOW_CLASSES:
                continue
            if control.get("visible") is not True or (
                    control.get("enabled") is not True):
                # A hidden or disabled control cannot be committed,
                # and a control whose state the enumeration did not
                # record is not evidenced as committable either
                # (hardening item 5): neither is this dialog's Save
                # control for the commit's purposes.
                continue
            if (control.get("owner_title"), control.get("owner_window_class")) != (
                    dialog.get("title"), dialog.get("window_class")):
                continue
            # The control's owning process must be the dialog's owning
            # process -- the process-owned case (target) or the
            # system-hosted case (a system host). The dialog's owner is
            # the authoritative process for its controls, not the
            # target, because a system-hosted picker's controls are
            # owned by the host, not the application. Comparing to the
            # dialog (rather than the target) covers both cases with
            # one check: for a process-owned dialog the dialog's owner
            # is the target, so the check is unchanged.
            if (control.get("pid"), control.get("identity")) != (
                    dialog.get("pid"), dialog.get("identity")):
                continue
            return control, ""
        return None, (f"no control of the save dialog "
                      f"{dialog['title']!r} is its Save control (declared "
                      f"titles {sorted(SAVE_CONTROL_TITLES)}, classes "
                      f"{sorted(SAVE_CONTROL_WINDOW_CLASSES)}, owner the "
                      f"bound dialog)")

    def commit_save_enter(self):
        """``(ok, detail)``: the Enter fallback for the save commit.

        Enter is a fallback only, and it is not blind: the dialog is
        re-bound by evidence first (a fresh
        :meth:`_rebind_save_dialog`, proving the foreground is the
        dialog and that it is the bound dialog -- the same window by
        full identity, or its continuation evidenced by the typed
        filename it carries), and only then is Enter sent. A dialog
        that cannot be re-bound refuses here, and the caller keeps
        the not-persisted verdict the first verification already
        earned. The runner reaches this
        act only after an evidenced Save activation was sent and the
        file still did not persist -- battery run #4's shape, where
        Enter was the *only* commit tried; here it is the second.
        """
        ok, detail = self._rebind_save_dialog(self._save_dialog)
        if not ok:
            return False, (f"the save dialog could not be re-bound by "
                           f"evidence for the Enter fallback: {detail}")
        ok, detail = osal.send_input("key", value="enter")
        if not ok:
            return False, f"save commit refused at 'key': {detail}"
        return True, ""

    def verify_saved(self, path, expected_text=None):
        """``(ok, detail)``: the saved file, verified on disk.

        The check reads the exact path the dispatch specified -- no
        substituted verify path, because a file at some other path is a
        different fact than the save the dispatch asked for. The path
        is polled for the verify window (a flush lands after the dialog
        closes, not necessarily with it); a file that never appears is
        the not-persisted fact, named as such. When the task typed text,
        the file's contents are read back and compared to it -- line
        endings normalised, a byte-order mark tolerated, because those
        are the editor's encodings of the same text -- and a mismatch
        is likewise not-persisted: the file that exists is not the file
        the dispatch's text makes.
        """
        for attempt in range(SAVE_VERIFY_ATTEMPTS):
            if attempt:
                self._sleep(SAVE_VERIFY_INTERVAL)
            if os.path.isfile(path):
                break
        else:
            return False, (f"no file exists at the save path {path!r} "
                           f"after the save gesture reported success; "
                           f"the gesture's ok is not evidence the file "
                           f"persisted")
        if expected_text is None:
            return True, ""
        try:
            with open(path, encoding="utf-8-sig") as handle:
                contents = handle.read()
        except (OSError, UnicodeDecodeError) as exc:
            return False, (f"the saved file at {path!r} could not be "
                           f"read back for verification: {exc}")
        if (contents.replace("\r\n", "\n")
                == expected_text.replace("\r\n", "\n")):
            return True, ""
        return False, (f"the file at {path!r} exists but its contents "
                       f"are not the typed text ({len(contents)} "
                       f"characters read back against "
                       f"{len(expected_text)} typed); the save did not "
                       f"persist the dispatch's text")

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
        ok, detail = hand.open_save_dialog()
        _step(record, "save_open", ok, detail)
        if not ok:
            return discharge(VERDICT_SAVE_FAILED, detail)
        ok, detail = hand.save_dialog_check()
        _step(record, "save_dialog", ok,
              detail or "the save dialog is bound as the input target")
        if not ok:
            return discharge(VERDICT_SAVE_DIALOG_NOT_BOUND, detail)
        ok, detail = hand.type_save_filename(plan["save_as"])
        record["input"].append({"kind": "save_as", "ok": bool(ok)})
        _step(record, "save", ok, detail)
        if not ok:
            return discharge(VERDICT_SAVE_FAILED, detail)
        outcome, detail = hand.commit_save_dialog()
        _step(record, "save_commit", bool(outcome),
              detail or "the bound dialog's Save control was activated "
                        "on its evidenced rectangle")
        if outcome is None:
            # The Save control could not be evidenced: no commit input
            # was sent, and none is improvised here -- no click at a
            # guessed point, no Enter into a dialog whose controls are
            # unproven. The named verdict is the whole discharge.
            return discharge(VERDICT_SAVE_COMMIT_UNAVAILABLE, detail)
        if not outcome:
            return discharge(VERDICT_SAVE_FAILED, detail)
        record["input"].append({"kind": "save_commit", "ok": True})
        expected = plan["text"] if "type" in plan["steps"] else None
        ok, detail = hand.verify_saved(plan["save_as"], expected)
        _step(record, "save_verify", ok,
              detail or "the saved file is verified on disk at the "
                        "dispatch-specified path")
        if not ok:
            # The Enter fallback exists for exactly one failure: the
            # evidenced Save activation was sent and the file did not
            # persist -- the dialog may still be open, its commit not
            # landed. A verification that failed any other way (the
            # file exists but its contents are not the dispatch's
            # text: the save DID commit, to a file that is not the
            # asked-for file) is not that failure, and Enter into a
            # dialog that has already closed would land in the
            # document (hardening item 4). The gate is the file's
            # existence, the fact that separates the two.
            if os.path.isfile(plan["save_as"]):
                return discharge(VERDICT_SAVE_NOT_PERSISTED, detail)
            # If the fallback also produces no file, the discharge is
            # the not-persisted verdict either way -- but its detail
            # must be the fallback's own outcome, not the first
            # verification's stale one: a refused fallback discharges
            # naming the refusal, with the first detail as context.
            enter_ok, enter_detail = hand.commit_save_enter()
            _step(record, "save_commit_enter", enter_ok,
                  enter_detail or "the Enter fallback was sent into "
                                  "the re-bound save dialog")
            if enter_ok:
                record["input"].append(
                    {"kind": "save_commit_enter", "ok": True})
                ok, verify_detail = hand.verify_saved(
                    plan["save_as"], expected)
                _step(record, "save_verify_fallback", ok,
                      verify_detail or "the saved file is verified on "
                                       "disk at the dispatch-specified "
                                       "path after the Enter fallback")
                if ok:
                    detail = ""
                else:
                    detail = verify_detail
            else:
                detail = (f"the Enter fallback was refused: "
                          f"{enter_detail}; the first verification "
                          f"reported: {detail}")
            if not ok:
                return discharge(VERDICT_SAVE_NOT_PERSISTED, detail)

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
