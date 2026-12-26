// The scheduler accepts a validated time or interval separately from ordinary settings.
// Keep the draft and the previous value until the operating system confirms the change.
function scheduleEditor(input, buttons, status, notice, otherSettings, refresh) {
  let saved = null, pending = false, revision = 0;
  function load(value, keepDraft = false) {
    if (saved !== null && saved !== String(value)) status.textContent = "";
    revision++;
    saved = String(value);
    if (!keepDraft) input.value = saved;
  }
  function dirty() { return saved !== null && String(input.value) !== saved; }
  input.oninput = () => { status.textContent = ""; };
  async function apply(action) {
    if (pending || saved === null) return false;
    const value = input.value, before = otherSettings();
    pending = true;
    for (const control of [input, ...buttons]) control.disabled = true;
    const show = (text, error = false) => {
      const edited = otherSettings() !== before;
      status.textContent = text;
      status.className = error ? "err" : "";
      notice.textContent = text + (edited ? " You made more changes. Save again to include them."
                                          : error ? " Other settings were saved." : "");
      notice.className = error || edited ? "err" : "";
    };
    show("Updating schedule… If Windows asks, confirm on this PC.");
    try {
      const result = await api("/api/schedule/task", {action, value, previous: saved});
      if (result.error) {
        show(result.error, true);
        if (result.schedule_changed) setTimeout(refresh, 0);
        return false;
      }
      if (action !== "remove") load(result.value);
      show(result.message);
      return true;
    } catch {
      show("Could not confirm the schedule change. Reload Settings and check the schedule.", true);
      return false;
    } finally {
      pending = false;
      for (const control of [input, ...buttons]) control.disabled = false;
    }
  }
  return {load, dirty, apply, valid: () => input.reportValidity(),
          get previous() { return saved; }, get revision() { return revision; }};
}
