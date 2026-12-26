// Retry against exactly the version the reader reviewed. Another save may have happened in the meantime.
async function saveSources(url, body, field) {
  let result = await api(url, body);
  while (result.source_merge) {
    const plan = result.source_merge;
    const rows = await reviewSources(plan, Boolean(body.settings));
    if (!rows) return {error: "Save canceled. Your edits are still in the form."};
    const settings = {...(body.settings || body), [field]: rows, [field + "_base"]: plan.current};
    body = body.settings ? {...body, settings} : settings;
    result = await api(url, body);
  }
  return result;
}

function sourceDescription(row) {
  const details = [row.name, row.enabled ? "Enabled" : "Disabled"];
  if (row.url) details.push(row.url);
  else {
    if (row.id) details.push(row.id);
    details.push(row.days ? row.days + " days" : "Automatic look-back");
  }
  return details.join(" · ");
}

function reviewSources(plan, backfill) {
  const dialog = document.getElementById("sourceReview");
  const form = dialog.querySelector("form");
  const groups = dialog.querySelector(".sources");
  groups.replaceChildren();
  for (const [index, row] of plan.rows.entries()) {
    if (!row.conflict) continue;
    const group = document.createElement("fieldset");
    const title = document.createElement("legend");
    title.textContent = row.name;
    group.append(title);
    for (const [value, caption] of [["mine", "My version"], ["saved", "Saved version"]]) {
      const label = document.createElement("label");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "source-" + index;
      radio.value = value;
      radio.required = true;
      const option = document.createElement("span");
      const heading = document.createElement("strong");
      heading.textContent = caption;
      option.append(heading, row[value].map(sourceDescription).join("\n") || "Remove from list");
      label.append(radio, option);
      group.append(label);
    }
    groups.append(group);
  }
  dialog.querySelector("button[type=submit]").textContent = backfill ? "Save and start backfill" : "Save choices";
  dialog.querySelector("button[value=cancel]").onclick = () => dialog.close("cancel");
  dialog.returnValue = "";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      if (dialog.returnValue !== "save") { resolve(null); return; }
      const choices = new FormData(form);
      resolve(plan.rows.flatMap((row, i) => row.conflict ? row[choices.get("source-" + i)] : [row]));
    }, {once: true});
    dialog.showModal();
    groups.scrollTop = 0;
  });
}
