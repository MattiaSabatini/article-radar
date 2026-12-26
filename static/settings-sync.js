// A field keeps its own last-seen server value. A stale tab sends only edits,
// and the server checks their baselines under the same lock as the write.
function settingsEditor(fields, timeKey, schedule, review) {
  const previous = {}, conflicts = new Map();
  let revision = 0;
  const display = value => Array.isArray(value) ? value.join(", ") : String(value ?? "");
  function read(key) {
    const input = fields[key][0];
    return input.type === "checkbox" ? input.checked : String(input.value);
  }
  function formatted(key, value) {
    return fields[key][0].type === "checkbox" ? !!value : display(value);
  }
  function adopt(key, value, keepDraft = false) {
    if (key === timeKey) {
      schedule.load(value, keepDraft);
      return;
    }
    previous[key] = value;
    if (!keepDraft) {
      const input = fields[key][0];
      if (input.type === "checkbox") input.checked = !!value;
      else input.value = display(value);
    }
  }
  function draft() {
    return Object.fromEntries(Object.keys(fields).filter(key => key !== timeKey).map(key => [key, read(key)]));
  }
  function changes(values) {
    const body = {}, base = {};
    for (const [key, value] of Object.entries(values)) {
      if (value === formatted(key, previous[key])) continue;
      body[key] = Array.isArray(previous[key]) ? value.split(",") : value;
      base[key] = previous[key];
    }
    if (Object.keys(body).length) body.settings_base = base;
    return body;
  }
  function accepted(values, body, result) {
    revision++;
    for (const key of Object.keys(body.settings_base || {})) {
      // Preserve further edits, including an edit back to the original value.
      adopt(key, result[key] ?? body[key], read(key) !== values[key]);
    }
  }
  function showConflicts() {
    review.hidden = !conflicts.size;
    review.textContent = "";
    for (const [key, value] of conflicts) {
      const [input, label] = fields[key];
      const row = document.createElement("p");
      const hidden = input.type === "password" || key === "telegram_token" || key === "openalex_api_key";
      const shown = typeof value === "boolean" ? (value ? "On" : "Off") : display(value);
      row.textContent = label + " changed on another device." +
        (hidden ? " " : " Saved value: " + (shown || "(empty)") + ". ");
      for (const [text, keep] of [["Use saved value", false], ["Keep my edit", true]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = text;
        button.onclick = () => {
          revision++;
          adopt(key, value, keep);
          conflicts.delete(key);
          showConflicts();
        };
        row.appendChild(button);
      }
      review.appendChild(row);
    }
  }
  function refresh(data, reset = false) {
    for (const key of Object.keys(fields)) {
      if (!(key in data)) continue;
      const incoming = data[key];
      const base = key === timeKey ? schedule.previous : previous[key];
      const current = read(key);
      if (reset || current === formatted(key, base) || current === formatted(key, incoming)) {
        adopt(key, incoming);
        conflicts.delete(key);
      } else if (formatted(key, base) !== formatted(key, incoming)) {
        conflicts.set(key, incoming);
      } else {
        conflicts.delete(key);
      }
    }
    showConflicts();
  }
  function ready() {
    if (conflicts.size) review.scrollIntoView({block: "center"});
    return !conflicts.size;
  }
  return {draft, changes, accepted, refresh, ready, get revision() { return revision + schedule.revision; }};
}
