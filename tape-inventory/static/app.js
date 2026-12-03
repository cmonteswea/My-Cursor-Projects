const ROLES = ["overview", "legend", "secondary_label", "barcode", "other"];
const app = document.querySelector("#app");

function route() {
  const hash = location.hash || "#/";
  if (hash.startsWith("#/asset/")) return review(hash.split("/")[2]);
  if (hash === "#/queue") return queue();
  if (hash === "#/export") return exportView();
  if (hash === "#/settings") return settingsView();
  return capture();
}

window.addEventListener("hashchange", route);

async function api(path, options) {
  const response = await fetch(path, options);
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Request failed");
    return body;
  }
  if (!response.ok) throw new Error("Request failed");
  return response;
}

function fileToPayload(file, role) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ role, name: file.name, data: reader.result });
    reader.onerror = () => reject(new Error("Could not read a photo"));
    reader.readAsDataURL(file);
  });
}

function capture() {
  app.innerHTML = `
    <section class="card">
      <h2>Photograph an asset</h2>
      <p class="meta">Add as many photos as you need. The same role can be used again. The app keeps every frame. Attaching a photo reads the legend before a file number is required. The read does not invent a file number. A spine number such as P14578 is a file number already on the asset and goes in COMMENTS. A barcode already on the asset is what the T row puts in ASSET_BARCODE. Settings can still set the barcode letters and the first number. That issued barcode stays on the asset and is left off the sheet.</p>
      <form id="capture">
        <div id="shots"></div>
        <p><button type="button" id="add-shot">Add another photo</button></p>
        <div class="grid">
          <label>Kind
            <select name="asset_kind">
              <option value="media_carrier">Media carrier</option>
              <option value="finished_good">Finished good</option>
              <option value="carton">Carton</option>
              <option value="unknown">Unknown</option>
            </select>
          </label>
          <label>Pallet id <input name="pallet_id" placeholder="P014"></label>
          <label>Layer <input name="layer"></label>
          <label>Position <input name="position"></label>
        </div>
        <h3>What is written on it</h3>
        <div class="grid">
          ${field("Title", "title")}
          ${field("Artist", "artist")}
          ${field("Date as written", "rel_rec_date")}
          ${field("Duration", "duration")}
          ${field("Speed", "speed")}
          ${field("Channels", "channel")}
          ${field("Format", "format")}
          ${field("Label", "label")}
          ${field("Studio", "studio")}
          ${field("Producer", "producer")}
          ${field("Engineer", "engineer")}
          <label>Audio or video
            <select name="content_type_code">
              <option value=""></option>
              <option>AUDIO</option>
              <option>VIDEO</option>
            </select>
          </label>
          ${field("UPC", "upc")}
          ${field("ISRC", "isrc")}
          ${field("Location", "location")}
          ${field("Repertoire id", "repertoire_id")}
          ${field("Digital filename, if written", "filename")}
          ${field("Box barcode, if it is a separate box code", "box_barcode")}
        </div>
        <label>Comments from the legend <textarea name="comments"></textarea></label>
        <label>File number
          <input name="file_number" placeholder="Leave blank until you have one">
        </label>
        <p class="meta">This is the FILE_NUMBER for this asset. Type it when you have it. The app does not invent one, and a spine number is not this field.</p>
        <p id="read-status" class="meta"></p>
        <h3>Already on the asset</h3>
        <p class="meta">Barcodes here are written to ASSET_BARCODE. File numbers here are written to COMMENTS, after any legend comment.</p>
        <div id="legacy-files"></div>
        <p><button type="button" id="add-legacy-file">Add a legacy file number</button></p>
        <div id="legacy-codes"></div>
        <p><button type="button" id="add-legacy-code">Add a legacy barcode</button></p>
        <h3>Recordings listed on the legend</h3>
        <div id="recordings"></div>
        <p><button type="button" id="add-recording">Add a recording</button></p>
        <div class="grid">
          <label>Machine confidence, 0 to 1 <input name="machine_confidence" inputmode="decimal" placeholder="optional"></label>
        </div>
        <label class="check"><input type="checkbox" name="illegible"> Something on the legend is illegible</label>
        <label class="check"><input type="checkbox" name="disagreement"> Typed text and handwriting disagree</label>
        <p class="meta">Until a confidence threshold is saved in Settings, a machine score cannot clear this asset. It stays in the queue for a person.</p>
        <p><button class="primary" type="submit">Save asset</button></p>
        <p id="capture-error" class="error"></p>
      </form>
    </section>`;
  const shots = document.querySelector("#shots");
  const addShot = (role) => {
    const block = document.createElement("div");
    block.className = "shot";
    block.innerHTML = `
      <label>Role
        <select class="role">${ROLES.map((item) => `<option ${item === role ? "selected" : ""}>${item}</option>`).join("")}</select>
      </label>
      <label>Photo <input class="file" type="file" accept="image/*" capture="environment"></label>`;
    block.querySelector(".file").addEventListener("change", () => readAttachedPhoto(block));
    shots.appendChild(block);
  };
  addShot("overview");
  addShot("legend");
  document.querySelector("#add-shot").onclick = () => addShot("legend");
  const addLegacy = (target, placeholder) => {
    const input = document.createElement("input");
    input.placeholder = placeholder;
    input.className = "legacy";
    document.querySelector(target).appendChild(input);
  };
  document.querySelector("#add-legacy-file").onclick = () => addLegacy("#legacy-files", "File number already on the asset");
  document.querySelector("#add-legacy-code").onclick = () => addLegacy("#legacy-codes", "Barcode already on the asset");
  document.querySelector("#add-recording").onclick = () => {
    const block = document.createElement("div");
    block.className = "grid recording";
    block.innerHTML = `${field("Recording title", "rec_title")}${field("Recording ISRC", "rec_isrc")}${field("Recording note", "rec_comments")}`;
    document.querySelector("#recordings").appendChild(block);
  };
  document.querySelector("#capture").onsubmit = async (event) => {
    event.preventDefault();
    const error = document.querySelector("#capture-error");
    error.textContent = "";
    try {
      const photos = [];
      for (const shot of shots.querySelectorAll(".shot")) {
        const file = shot.querySelector(".file").files[0];
        if (!file) continue;
        photos.push(await fileToPayload(file, shot.querySelector(".role").value));
      }
      if (!photos.length) throw new Error("Add at least one photo.");
      const form = new FormData(event.target);
      const recordings = [...document.querySelectorAll(".recording")].map((block) => ({
        title: block.querySelector("[name=rec_title]").value,
        isrc: block.querySelector("[name=rec_isrc]").value,
        comments: block.querySelector("[name=rec_comments]").value,
      })).filter((item) => item.title.trim());
      const asset = await api("/api/assets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          photos,
          asset_kind: form.get("asset_kind"),
          pallet_id: form.get("pallet_id"),
          layer: form.get("layer"),
          position: form.get("position"),
          title: form.get("title"),
          artist: form.get("artist"),
          rel_rec_date: form.get("rel_rec_date"),
          duration: form.get("duration"),
          speed: form.get("speed"),
          channel: form.get("channel"),
          format: form.get("format"),
          label: form.get("label"),
          studio: form.get("studio"),
          producer: form.get("producer"),
          engineer: form.get("engineer"),
          content_type_code: form.get("content_type_code"),
          upc: form.get("upc"),
          isrc: form.get("isrc"),
          location: form.get("location"),
          repertoire_id: form.get("repertoire_id"),
          comments: form.get("comments"),
          filename: form.get("filename"),
          box_barcode: form.get("box_barcode"),
          file_number: form.get("file_number"),
          machine_confidence: form.get("machine_confidence"),
          illegible: form.get("illegible") === "on",
          disagreement: form.get("disagreement") === "on",
          legacy_file_numbers: [...document.querySelectorAll("#legacy-files .legacy")].map((node) => node.value),
          legacy_barcodes: [...document.querySelectorAll("#legacy-codes .legacy")].map((node) => node.value),
          recordings,
        }),
      });
      location.hash = `#/asset/${asset.id}`;
    } catch (err) {
      error.textContent = err.message;
    }
  };
}

function field(label, name) {
  return `<label>${label}<input name="${name}"></label>`;
}

const READ_FIELDS = [
  "title", "artist", "rel_rec_date", "duration", "speed", "channel", "format", "label",
  "studio", "producer", "engineer", "content_type_code", "upc", "isrc", "location",
  "repertoire_id", "filename", "box_barcode", "comments",
];

function fillFromRead(read) {
  for (const name of READ_FIELDS) {
    const input = document.querySelector(`#capture [name=${name}]`);
    const value = (read[name] || "").trim();
    if (!input || !value) continue;
    if (input.value && input.dataset.fromRead !== "1") continue;
    input.value = value;
    input.dataset.fromRead = "1";
  }
  const fileNumber = document.querySelector("#capture [name=file_number]");
  if (fileNumber && fileNumber.dataset.fromRead === "1") fileNumber.value = "";
  for (const value of read.legacy_file_numbers || []) addLegacyValue("#legacy-files", value);
  for (const value of read.legacy_barcodes || []) addLegacyValue("#legacy-codes", value);
  for (const recording of read.recordings || []) addRecording(recording);
}

function addLegacyValue(target, value) {
  const existing = [...document.querySelectorAll(`${target} .legacy`)].map((node) => node.value.trim());
  if (!value || existing.includes(value)) return;
  const input = document.createElement("input");
  input.placeholder = target.includes("file") ? "File number already on the asset" : "Barcode already on the asset";
  input.className = "legacy";
  input.value = value;
  input.dataset.fromRead = "1";
  document.querySelector(target).appendChild(input);
}

function addRecording(recording) {
  const title = (recording.title || "").trim();
  if (!title) return;
  const already = [...document.querySelectorAll(".recording [name=rec_title]")].some((node) => node.value.trim() === title);
  if (already) return;
  const block = document.createElement("div");
  block.className = "grid recording";
  block.innerHTML = `${field("Recording title", "rec_title")}${field("Recording ISRC", "rec_isrc")}${field("Recording note", "rec_comments")}`;
  block.querySelector("[name=rec_title]").value = title;
  block.querySelector("[name=rec_isrc]").value = recording.isrc || "";
  block.querySelector("[name=rec_comments]").value = recording.comments || "";
  document.querySelector("#recordings").appendChild(block);
}

async function readAttachedPhoto(block) {
  const file = block.querySelector(".file").files[0];
  const status = document.querySelector("#read-status");
  if (!file) return;
  status.textContent = "Reading the photo…";
  try {
    const photo = await fileToPayload(file, block.querySelector(".role").value);
    const read = await api("/api/read", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ photo }),
    });
    fillFromRead(read);
    const unread = (read.unread || []).filter(Boolean);
    status.textContent = unread.length
      ? `Read the photo. Still blank: ${unread.join(", ")}.`
      : "Read the photo.";
  } catch (err) {
    status.textContent = err.message;
  }
}

async function queue() {
  const data = await api("/api/assets");
  const waiting = data.assets.filter((asset) => !asset.export_ready);
  const cleared = data.assets.filter((asset) => asset.export_ready);
  app.innerHTML = `
    <section class="card">
      <h2>Review queue</h2>
      <p class="meta">${thresholdText(data.settings)} Cleared assets stay out of this list and are the only ones exported.</p>
      ${waiting.length ? waiting.map(queueCard).join("") : "<p>The queue is empty.</p>"}
    </section>
    <section class="card">
      <h2>Cleared</h2>
      ${cleared.length ? cleared.map(queueCard).join("") : "<p>Nothing is cleared yet.</p>"}
    </section>`;
}

function thresholdText(settings) {
  if (settings.confidence_threshold === null || settings.confidence_threshold === undefined) {
    return "No confidence threshold is saved, so a machine score cannot clear a row.";
  }
  return `A machine score at or above ${settings.confidence_threshold} can clear a row that is not otherwise in question.`;
}

function normTitle(value) {
  return (value || "")
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function legendBeside(asset, item) {
  if (item.key === "track") {
    const listed = (asset.recordings || []).some((recording) => normTitle(recording.title) === normTitle(item.value));
    return { open: !listed, text: listed ? item.value : "Not on the legend" };
  }
  const value = (asset[item.key] || "").trim();
  return { open: !value, text: value || "Empty" };
}

function releaseCard(asset) {
  const suggestions = asset.suggestions || [];
  if (!asset.lookup_source && !suggestions.length) return "";
  const rows = suggestions.map((item, index) => {
    const legend = legendBeside(asset, item);
    const pending = item.status === "pending";
    const note = item.status === "accepted" ? "Accepted onto the asset" : item.status === "dismissed" ? "Dismissed" : legend.open ? "" : "Legend value stays";
    return `<div class="suggest">
      <div><span class="meta">${escapeText(item.label)} on the legend</span><strong>${escapeText(legend.text)}</strong></div>
      <div><span class="meta">Suggestion</span><strong>${escapeText(item.value)}</strong>
        <div class="row">
          ${pending && legend.open ? `<button type="button" data-suggestion="accept" data-index="${index}">Accept</button>` : ""}
          ${pending ? `<button type="button" class="warn" data-suggestion="dismiss" data-index="${index}">Dismiss</button>` : `<span class="meta">${note}</span>`}
          ${pending && !legend.open ? `<span class="meta">${note}</span>` : ""}
        </div>
      </div>
    </div>`;
  }).join("");
  const missing = (asset.missing_titles || []).length
    ? `<p class="meta">Songs on this release that are not on the legend: ${escapeText(asset.missing_titles.join(", "))}</p>`
    : "";
  const source = asset.lookup_url
    ? `<a href="${escapeAttr(asset.lookup_url)}">${escapeText(asset.lookup_source)}</a>`
    : escapeText(asset.lookup_source || "the release");
  return `<section class="card">
    <h2>Suggestions beside the legend</h2>
    <p class="meta">From ${source}. Nothing is written until each suggestion is accepted. A value already on the legend stays.</p>
    ${missing}
    ${rows || "<p class='meta'>This release had no fields that map onto the sheet.</p>"}
    <p id="suggest-error" class="error"></p>
  </section>`;
}

function matchCard(asset) {
  const matches = (asset.matches || []).filter((item) => item.status !== "dismissed");
  if (!matches.length) return "";
  const rows = matches.map((item) => {
    const otherIsLater = item.earlier_id === asset.id;
    const otherId = otherIsLater ? item.later_id : item.earlier_id;
    const otherFile = otherIsLater ? item.later_file : item.earlier_file;
    const otherTitle = otherIsLater ? item.later_title : item.earlier_title;
    const otherArtist = otherIsLater ? item.later_artist : item.earlier_artist;
    const actions = item.status === "pending"
      ? `<div class="row"><button type="button" data-match="confirm" data-id="${item.id}">Confirm match</button><button type="button" class="warn" data-match="dismiss" data-id="${item.id}">Dismiss</button></div>`
      : `<p class="meta">Confirmed. These two assets stay separate.</p>`;
    return `<article>
      <span class="pill wait">${item.status === "pending" ? "Possible match" : "Match confirmed"}</span>
      <p><a href="#/asset/${otherId}">File ${otherFile}</a> · ${escapeText(otherArtist || "No artist")} · ${escapeText(otherTitle || "Untitled")}</p>
      <p class="meta">Shared titles: ${escapeText((item.shared_titles || []).join(", "))}</p>
      ${actions}
    </article>`;
  }).join("");
  return `<section class="card"><h2>Possible matches</h2><p class="meta">A match is only a flag. Confirming it does not merge the assets or copy a legend.</p>${rows}<p id="match-error" class="error"></p></section>`;
}

function queueCard(asset) {
  const state = asset.export_ready ? "ok" : "wait";
  return `<article class="queue-item">
    <div>
      <span class="pill ${state}">${asset.review_state}</span>
      <strong> ${asset.title || "Untitled"} </strong>
      <div class="meta">File ${escapeText(asset.file_number)} · ASSET_BARCODE ${escapeText(sheetBarcode(asset))} · ${asset.photos.length} photo${asset.photos.length === 1 ? "" : "s"} ${(asset.matches || []).some((item) => item.status === "pending") ? '<span class="pill wait">Possible match</span>' : ""}</div>
    </div>
    <a class="button" href="#/asset/${asset.id}">Open</a>
  </article>`;
}

async function review(id) {
  const asset = await api(`/api/assets/${id}`);
  app.innerHTML = `
    <section class="card">
      <div class="ids">
        <div class="id"><span class="meta">FILE_NUMBER</span><strong>${escapeText(asset.file_number)}</strong></div>
        <div class="id"><span class="meta">ASSET_BARCODE</span><strong>${escapeText(sheetBarcode(asset))}</strong></div>
        <div class="id"><span class="meta">Issued barcode, not on the sheet</span><strong>${escapeText(asset.issued_barcode)}</strong></div>
      </div>
      <p class="meta">The T row uses the file number entered for this asset. ASSET_BARCODE is the barcode already on the asset. COMMENTS on that row is ${escapeText(asset.sheet_comments || "empty")}. The issued barcode stays here and is not written to a column.</p>
      <p><span class="pill ${asset.export_ready ? "ok" : "wait"}">${asset.export_ready ? "Cleared for export" : "In the queue"}</span>
      ${asset.machine_confidence === null ? "" : `<span class="pill">machine ${asset.machine_confidence}</span>`}</p>
      <div class="gallery">${asset.photos.map((photo) => `<figure><img src="${photo.url}" alt="${photo.role}"><figcaption class="meta">${photo.role} ${photo.ordinal}</figcaption></figure>`).join("")}</div>
      <form id="more">
        <div class="grid">
          <label>Role <select name="role">${ROLES.map((role) => `<option>${role}</option>`).join("")}</select></label>
          <label>Another photo <input name="file" type="file" accept="image/*" capture="environment"></label>
        </div>
        <button type="submit">Keep this photo on the asset</button>
      </form>
    </section>
    ${matchCard(asset)}
    ${releaseCard(asset)}
    <section class="card">
      <h2>Review</h2>
      <form id="review">
        <div class="grid">
          <label>Kind
            <select name="asset_kind">
              ${["media_carrier", "finished_good", "carton", "unknown"].map((kind) => `<option ${kind === asset.asset_kind ? "selected" : ""}>${kind}</option>`).join("")}
            </select>
          </label>
          ${reviewField("File number", "file_number", asset.file_number)}
          ${reviewField("Title", "title", asset.title)}
          ${reviewField("Artist", "artist", asset.artist)}
          ${reviewField("Date as written", "rel_rec_date", asset.rel_rec_date)}
          ${reviewField("Duration", "duration", asset.duration)}
          ${reviewField("Speed", "speed", asset.speed)}
          ${reviewField("Channels", "channel", asset.channel)}
          ${reviewField("Format", "format", asset.format)}
          ${reviewField("Label", "label", asset.label)}
          ${reviewField("Studio", "studio", asset.studio)}
          ${reviewField("Producer", "producer", asset.producer)}
          ${reviewField("Engineer", "engineer", asset.engineer)}
          ${reviewField("Audio or video", "content_type_code", asset.content_type_code)}
          ${reviewField("UPC", "upc", asset.upc)}
          ${reviewField("ISRC", "isrc", asset.isrc)}
          ${reviewField("Location", "location", asset.location)}
          ${reviewField("Repertoire id", "repertoire_id", asset.repertoire_id)}
          ${reviewField("Filename", "filename", asset.filename)}
          ${reviewField("Box barcode", "box_barcode", asset.box_barcode)}
        </div>
        <label>Comments <textarea name="comments">${escapeText(asset.comments || "")}</textarea></label>
        <h3>File numbers already on the asset</h3>
        <p class="meta">These go in COMMENTS. They are not FILE_NUMBER.</p>
        <div id="legacy-files">${(asset.legacy_file_numbers || []).map((value) => `<input class="legacy" value="${escapeAttr(value)}">`).join("")}</div>
        <p><button type="button" id="add-legacy-file">Add a legacy file number</button></p>
        <h3>Barcodes already on the asset</h3>
        <p class="meta">These go in ASSET_BARCODE.</p>
        <div id="legacy-codes">${(asset.legacy_barcodes || []).map((value) => `<input class="legacy" value="${escapeAttr(value)}">`).join("")}</div>
        <p><button type="button" id="add-legacy-code">Add a legacy barcode</button></p>
        <h3>Recordings on the legend</h3>
        <div id="recordings">${(asset.recordings || []).map((item) => recordingBlock(item)).join("")}</div>
        <p><button type="button" id="add-recording">Add a recording</button></p>
        <label class="check"><input type="checkbox" name="illegible" ${asset.illegible ? "checked" : ""}> Illegible text remains</label>
        <label class="check"><input type="checkbox" name="disagreement" ${asset.disagreement ? "checked" : ""}> Typed text and handwriting still disagree</label>
        <div class="row">
          <button class="primary" name="action" value="accept">Accept</button>
          <button name="action" value="correct">Save corrections</button>
          <button class="warn" name="action" value="question">Keep in question</button>
          <button class="warn" name="action" value="recapture">Needs another photo</button>
        </div>
        <p id="review-error" class="error"></p>
      </form>
    </section>`;
  document.querySelector("#add-legacy-file").onclick = () => addInput("#legacy-files");
  document.querySelector("#add-legacy-code").onclick = () => addInput("#legacy-codes");
  document.querySelector("#add-recording").onclick = () => {
    document.querySelector("#recordings").insertAdjacentHTML("beforeend", recordingBlock({}));
  };
  document.querySelector("#more").onsubmit = async (event) => {
    event.preventDefault();
    const file = event.target.file.files[0];
    if (!file) return;
    const photo = await fileToPayload(file, event.target.role.value);
    await api(`/api/assets/${id}/photos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ photos: [photo] }),
    });
    review(id);
  };
  document.querySelectorAll("[data-suggestion]").forEach((button) => {
    button.onclick = async () => {
      const error = document.querySelector("#suggest-error");
      error.textContent = "";
      try {
        await api(`/api/assets/${id}/suggestions`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ index: Number(button.dataset.index), action: button.dataset.suggestion }),
        });
        review(id);
      } catch (err) {
        error.textContent = err.message;
      }
    };
  });
  document.querySelectorAll("[data-match]").forEach((button) => {
    button.onclick = async () => {
      const error = document.querySelector("#match-error");
      error.textContent = "";
      try {
        await api(`/api/matches/${button.dataset.id}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: button.dataset.match }),
        });
        review(id);
      } catch (err) {
        error.textContent = err.message;
      }
    };
  });
  document.querySelector("#review").onsubmit = async (event) => {
    event.preventDefault();
    const error = document.querySelector("#review-error");
    error.textContent = "";
    const submitter = event.submitter;
    const form = new FormData(event.target);
    const recordings = [...document.querySelectorAll(".recording")].map((block) => ({
      title: block.querySelector("[name=rec_title]").value,
      isrc: block.querySelector("[name=rec_isrc]").value,
      comments: block.querySelector("[name=rec_comments]").value,
    }));
    try {
      await api(`/api/assets/${id}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: submitter.value,
          asset_kind: form.get("asset_kind"),
          title: form.get("title"),
          artist: form.get("artist"),
          rel_rec_date: form.get("rel_rec_date"),
          duration: form.get("duration"),
          speed: form.get("speed"),
          channel: form.get("channel"),
          format: form.get("format"),
          label: form.get("label"),
          studio: form.get("studio"),
          producer: form.get("producer"),
          engineer: form.get("engineer"),
          content_type_code: form.get("content_type_code"),
          upc: form.get("upc"),
          isrc: form.get("isrc"),
          location: form.get("location"),
          repertoire_id: form.get("repertoire_id"),
          comments: form.get("comments"),
          file_number: form.get("file_number"),
          filename: form.get("filename"),
          box_barcode: form.get("box_barcode"),
          illegible: form.get("illegible") === "on",
          disagreement: form.get("disagreement") === "on",
          legacy_file_numbers: [...document.querySelectorAll("#legacy-files .legacy")].map((node) => node.value),
          legacy_barcodes: [...document.querySelectorAll("#legacy-codes .legacy")].map((node) => node.value),
          recordings,
        }),
      });
      review(id);
    } catch (err) {
      error.textContent = err.message;
    }
  };
}

function reviewField(label, name, value) {
  return `<label>${label}<input name="${name}" value="${escapeAttr(value || "")}"></label>`;
}

function recordingBlock(item) {
  return `<div class="grid recording">${fieldValue("Recording title", "rec_title", item.title || "")}${fieldValue("Recording ISRC", "rec_isrc", item.isrc || "")}${fieldValue("Recording note", "rec_comments", item.comments || "")}</div>`;
}

function fieldValue(label, name, value) {
  return `<label>${label}<input name="${name}" value="${escapeAttr(value)}"></label>`;
}

function addInput(selector) {
  const input = document.createElement("input");
  input.className = "legacy";
  document.querySelector(selector).appendChild(input);
}

function escapeAttr(value) {
  return String(value).replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

function escapeText(value) {
  return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;");
}

async function exportView() {
  const data = await api("/api/assets");
  const ready = data.assets.filter((asset) => asset.export_ready);
  const waiting = data.assets.filter((asset) => !asset.export_ready);
  app.innerHTML = `
    <section class="card">
      <h2>MLS workbook</h2>
      <p class="meta">Sheet1, columns A–AK. One T row per cleared asset. An R row only when that legend lists a recording. ${waiting.length} asset${waiting.length === 1 ? "" : "s"} stay in the queue and out of the file.</p>
      <p><a class="button primary" href="/api/export.xlsx">Download mls-upload.xlsx</a></p>
      ${ready.map((asset) => `<p><strong>${escapeText(asset.title || "Untitled")}</strong> <span class="meta">T row · FILE_NUMBER ${escapeText(asset.file_number)} · ASSET_BARCODE ${escapeText(sheetBarcode(asset))}${asset.recordings.length ? ` · ${asset.recordings.length} R row${asset.recordings.length === 1 ? "" : "s"}` : ""}</span></p>`).join("") || "<p>No cleared assets yet.</p>"}
    </section>`;
}

function sheetBarcode(asset) {
  const codes = asset.legacy_barcodes || [];
  return codes.length ? codes.join(", ") : "none on the asset";
}

async function settingsView() {
  const data = await api("/api/settings");
  const barcodeLocked = data.barcodes_issued ? "disabled" : "";
  app.innerHTML = `
    <section class="card">
      <h2>Barcode prefix</h2>
      <p class="meta">Before the first barcode is issued, set the letters and the first number. The issued value is the letters plus that number, and the number then increases by 1. An issued barcode is never reused. It is kept on the asset and is not written to the workbook. ASSET_BARCODE is a barcode already on the asset. File numbers are typed on each asset. There is no file-number counter.</p>
      <form id="sequence">
        <div class="grid">
          <label>Barcode letters
            <input name="barcode_prefix" value="${escapeAttr(data.barcode_prefix || "")}" maxlength="12" placeholder="K" ${barcodeLocked}>
          </label>
          <label>First barcode number
            <input name="barcode_start" inputmode="numeric" value="${data.next_barcode}" ${barcodeLocked}>
          </label>
        </div>
        <p class="meta">Next issued barcode: ${data.next_barcode_value}. It stays off the sheet.</p>
        ${data.barcodes_issued ? "<p class=\"meta\">A barcode has been issued, so the prefix and start stay as they are.</p>" : ""}
        <button class="primary" type="submit">Save barcode start</button>
      </form>
      <p id="sequence-error" class="error"></p>
    </section>
    <section class="card">
      <h2>Confidence threshold</h2>
      <p class="meta">Leave this empty and a machine score cannot clear a row. A person accepts or corrects it.</p>
      <form id="threshold">
        <label>Threshold from 0 to 1 <input name="confidence_threshold" value="${data.confidence_threshold ?? ""}" placeholder="not set"></label>
        <button class="primary" type="submit">Save threshold</button>
      </form>
      <p id="settings-error" class="error"></p>
    </section>`;
  document.querySelector("#sequence").onsubmit = async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const body = {};
    if (!data.barcodes_issued) {
      body.barcode_prefix = form.get("barcode_prefix");
      body.barcode_start = form.get("barcode_start");
    }
    try {
      await api("/api/settings/sequence", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      settingsView();
    } catch (err) {
      document.querySelector("#sequence-error").textContent = err.message;
    }
  };
  document.querySelector("#threshold").onsubmit = async (event) => {
    event.preventDefault();
    const value = new FormData(event.target).get("confidence_threshold");
    try {
      await api("/api/settings/threshold", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confidence_threshold: value }),
      });
      settingsView();
    } catch (err) {
      document.querySelector("#settings-error").textContent = err.message;
    }
  };
}

route();
