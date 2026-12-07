"use strict";

const status = document.getElementById("status");
if (typeof io !== "function") {
  status.textContent = "Drawing connection unavailable";
} else {
  initializeBoard();
}

function initializeBoard() {
  const get = (id) => document.getElementById(id);
  const socket = io({ autoConnect: false });
  const canvas = get("canvas");
  const previewCanvas = get("shapePreview");

  const ctx = canvas.getContext("2d", {
    willReadFrequently: true
  });

  const preview = previewCanvas.getContext("2d");

  const CANVAS_ASPECT_RATIO = 16 / 9;
  const MAX_CANVAS_DPR = 3;
  const cursorLayer = get("cursors");
  const roster = get("artists");
  const colorPicker = get("color");
  const sizeSlider = get("size");
  const presetColors = [...document.querySelectorAll("[data-color]")];
  const toolButtons = [...document.querySelectorAll("[data-tool]")];
  const nameDialog = get("nameDialog");
  const createDialog = get("createDialog");
  const shareDialog = get("shareDialog");
  const clearButton = get("clear");
  const notice = get("notice");
  const cursors = new Map();
  const artistColors = ["#99432a", "#295e55", "#594699", "#3c5889", "#943466", "#7c541c"];

  let name = sessionStorage.getItem("whiteboard-name") || "";
  let history = [];
  let synced = false;
  let artistCount = 0;
  let tool = "pen";
  let stroke = null;
  let cursorTimer = null;
  let pendingCursor = null;
  let noticeTimer = null;

  function announce(message) {
    clearTimeout(noticeTimer);
    notice.hidden = false;
    notice.textContent = message;
    noticeTimer = setTimeout(() => {
      notice.textContent = "";
      notice.hidden = true;
    }, 4200);
  }

  function ready() {
    return socket.connected && synced;
  }

  function updateStatus(message = "Syncing…") {
    status.textContent = ready() ? artistCount + " online" : message;
    status.dataset.ready = String(ready());
    get("undo").disabled = !ready();
    get("export").disabled = !ready();
    if (clearButton) clearButton.disabled = !ready();
  }

  function normalizedPoint(event) {
    const rect = canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
    };
  }

  function floodFill(context, segment, width, height) {
    const image = context.getImageData(0, 0, width, height);
    const pixels = new Uint32Array(image.data.buffer);
    const rgb = Number.parseInt(segment.color.slice(1), 16);
    const rgba = new Uint8Array([rgb >> 16, rgb >> 8, rgb, 255]);
    const fill = new Uint32Array(rgba.buffer)[0];
    const startX = Math.min(width - 1, Math.floor(segment.x1 * width));
    const startY = Math.min(height - 1, Math.floor(segment.y1 * height));
    const start = startY * width + startX;
    const target = pixels[start];
    if (target === fill) return;

    const queue = new Uint32Array(pixels.length);
    let end = 0;
    function visit(index) {
      if (pixels[index] !== target) return;
      pixels[index] = fill;
      queue[end++] = index;
    }
    visit(start);
    for (let cursor = 0; cursor < end; cursor++) {
      const index = queue[cursor];
      const x = index % width;
      if (x > 0) visit(index - 1);
      if (x < width - 1) visit(index + 1);
      if (index >= width) visit(index - width);
      if (index < pixels.length - width) visit(index + width);
    }
    context.putImageData(image, 0, 0);
  }

  function paint(context, segment) {
    const { width, height } = context.canvas;
    if (segment.tool === "fill") {
      floodFill(context, segment, width, height);
      return;
    }
    context.save();
    context.globalCompositeOperation = segment.tool === "eraser" ? "destination-out" : "source-over";
    context.lineWidth = segment.width * width / 1000;
    context.lineCap = "round";
    context.strokeStyle = segment.color;
    context.fillStyle = segment.color;
    const x1 = segment.x1 * width;
    const y1 = segment.y1 * height;
    const x2 = segment.x2 * width;
    const y2 = segment.y2 * height;
    if (segment.tool === "rectangle") {
      context.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    } else {
      context.beginPath();
      if (x1 === x2 && y1 === y2) {
        context.arc(x1, y1, context.lineWidth / 2, 0, 2 * Math.PI);
        context.fill();
      } else {
        if (segment.tool === "circle" && x1 !== x2 && y1 !== y2) {
          context.ellipse((x1 + x2) / 2, (y1 + y2) / 2,
            Math.abs(x2 - x1) / 2, Math.abs(y2 - y1) / 2, 0, 0, 2 * Math.PI);
        } else {
          context.moveTo(x1, y1);
          context.lineTo(x2, y2);
        }
        context.stroke();
      }
    }
    context.restore();
  }

  function redraw() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    for (const segment of history) paint(ctx, segment);
  }

  function resizeCanvas() {
    const rect = canvas.getBoundingClientRect();

    if (!rect.width || !rect.height) return;

    const dpr = Math.min(
      window.devicePixelRatio || 1,
      MAX_CANVAS_DPR
    );

    const width = Math.round(rect.width * dpr);
    const height = Math.round(rect.height * dpr);

    if (
      canvas.width === width &&
      canvas.height === height &&
      previewCanvas.width === width &&
      previewCanvas.height === height
    ) {
      return;
    }

    canvas.width = width;
    canvas.height = height;

    previewCanvas.width = width;
    previewCanvas.height = height;

    redraw();
  }

  const canvasResizeObserver = new ResizeObserver(resizeCanvas);
  canvasResizeObserver.observe(canvas);
  resizeCanvas();

  function artistColor(id) {
    return artistColors[parseInt(id.slice(0, 4), 16) % artistColors.length];
  }

  function updateRoster(artists) {
    artistCount = artists.length;
    roster.replaceChildren();
    for (const artist of artists.slice(0, 4)) {
      const avatar = document.createElement("span");
      avatar.className = "artist-avatar";
      avatar.title = artist.name;
      avatar.setAttribute("aria-label", artist.name);
      avatar.setAttribute("role", "img");
      avatar.textContent = artist.name.split(" ").slice(0, 2)
        .map((part) => Array.from(part)[0].toUpperCase()).join("");
      avatar.style.setProperty("--artist-color", artistColor(artist.id));
      roster.append(avatar);
    }
    if (artistCount > 4) {
      const more = document.createElement("span");
      more.className = "artist-avatar";
      more.textContent = "+" + (artistCount - 4);
      more.style.setProperty("--artist-color", "#49433c");
      roster.append(more);
    }
    updateStatus();
  }

  function showCursor({ artist, name: artistName, x, y }) {
    let cursor = cursors.get(artist);
    if (!cursor) {
      cursor = document.createElement("span");
      cursor.className = "remote-cursor";
      cursor.textContent = artistName;
      cursor.style.setProperty("--artist-color", artistColor(artist));
      cursors.set(artist, cursor);
      cursorLayer.append(cursor);
    }
    const offsetX = x > 0.72 ? "calc(-100% - 5px)" : "5px";
    const offsetY = y > 0.9 ? "calc(-100% - 5px)" : "5px";
    cursor.style.left = (x * 100) + "%";
    cursor.style.top = (y * 100) + "%";
    cursor.style.transform = "translate(" + offsetX + ", " + offsetY + ")";
    cursor.style.setProperty("--dot-left", x > 0.72 ? "calc(100% + 1px)" : "-9px");
    cursor.style.setProperty("--dot-top", y > 0.9 ? "calc(100% + 1px)" : "-9px");
  }

  function queueCursor(point) {
    pendingCursor = point;
    if (cursorTimer !== null) return;
    cursorTimer = setTimeout(() => {
      if (ready()) socket.volatile.emit("cursor_move", pendingCursor);
      cursorTimer = null;
    }, 40);
  }

  function hideCursor() {
    clearTimeout(cursorTimer);
    cursorTimer = null;
    if (pendingCursor && socket.connected) socket.emit("cursor_hidden");
    pendingCursor = null;
  }

  function drawingSegment(point) {
    return {
      stroke: stroke.id,
      x1: stroke.point.x,
      y1: stroke.point.y,
      x2: point.x,
      y2: point.y,
      width: stroke.width,
      tool: stroke.tool,
      color: stroke.color,
    };
  }

  function sendSegment(point) {
    socket.emit("draw_segment", drawingSegment(point));
    stroke.point = point;
    stroke.moved = true;
  }

  function stopDrawing() {
    const pointer = stroke?.pointer;
    stroke = null;
    preview.clearRect(0, 0, canvas.width, canvas.height);
    if (pointer !== undefined && canvas.hasPointerCapture(pointer)) {
      canvas.releasePointerCapture(pointer);
    }
  }

  canvas.addEventListener("pointerdown", (event) => {
    if (!ready() || !event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      (byte) => byte.toString(16).padStart(2, "0")).join("");
    stroke = {
      id,
      pointer: event.pointerId,
      point: normalizedPoint(event),
      width: Number(sizeSlider.value),
      color: colorPicker.value,
      tool,
      moved: false,
    };
    canvas.setPointerCapture(event.pointerId);
    queueCursor(stroke.point);
    if (stroke.tool === "fill") {
      sendSegment(stroke.point);
      stopDrawing();
    }
  });

  canvas.addEventListener("pointermove", (event) => {
    if (!ready() || !event.isPrimary) return;
    const point = normalizedPoint(event);
    queueCursor(point);
    if (stroke?.pointer !== event.pointerId) return;
    if (stroke.tool === "pen" || stroke.tool === "eraser") {
      if (point.x !== stroke.point.x || point.y !== stroke.point.y) sendSegment(point);
    } else {
      preview.clearRect(0, 0, canvas.width, canvas.height);
      paint(preview, drawingSegment(point));
    }
  });

  canvas.addEventListener("pointerup", (event) => {
    if (stroke?.pointer !== event.pointerId) return;
    const point = normalizedPoint(event);
    if (!stroke.moved || point.x !== stroke.point.x || point.y !== stroke.point.y) sendSegment(point);
    stopDrawing();
    if (event.pointerType === "touch") hideCursor();
  });

  for (const type of ["pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(type, (event) => {
      if (stroke?.pointer === event.pointerId) {
        stopDrawing();
        hideCursor();
      }
    });
  }
  canvas.addEventListener("pointerleave", hideCursor);
  window.addEventListener("blur", () => {
    stopDrawing();
    hideCursor();
  });

  function setTool(next) {
    tool = next;
    for (const button of toolButtons) {
      button.setAttribute("aria-pressed", String(button.dataset.tool === tool));
    }
  }

  function showColors() {
    for (const button of presetColors) {
      button.setAttribute("aria-pressed", String(button.dataset.color.toLowerCase() === colorPicker.value));
    }
  }

  for (const button of toolButtons) {
    button.addEventListener("click", () => setTool(button.dataset.tool));
  }
  colorPicker.addEventListener("input", () => {
    if (tool === "eraser") setTool("pen");
    showColors();
  });
  for (const button of presetColors) {
    button.addEventListener("click", () => {
      colorPicker.value = button.dataset.color;
      if (tool === "eraser") setTool("pen");
      showColors();
    });
  }
  sizeSlider.addEventListener("input", () => {
    get("sizeValue").textContent = sizeSlider.value + " px";
  });
  showColors();

  function sendAction(event, successMessage) {
    if (!ready()) return;
    stopDrawing();
    socket.timeout(5000).emit(event, (error, result) => {
      if (error) announce("The server did not confirm that action. Check your connection.");
      else announce(result?.ok ? successMessage : result?.message || "Action unavailable.");
    });
  }

  get("undo").addEventListener("click", () => sendAction("undo_stroke", "Last stroke undone."));
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.repeat || (!event.ctrlKey && !event.metaKey) || event.shiftKey ||
        event.key.toLowerCase() !== "z" || document.querySelector("dialog[open]") ||
        event.target.closest("input, textarea, [contenteditable]") || !ready()) return;
    event.preventDefault();
    sendAction("undo_stroke", "Last stroke undone.");
  });
  clearButton?.addEventListener("click", () => {
    if (ready() && confirm("Clear this board for everyone?")) {
      sendAction("clear_board", "Board cleared.");
    }
  });

  get("export").addEventListener("click", () => {
    const artwork = document.createElement("canvas");
    artwork.width = canvas.width;
    artwork.height = canvas.height;
    const exportContext = artwork.getContext("2d");
    exportContext.drawImage(canvas, 0, 0);
    exportContext.globalCompositeOperation = "destination-over";
    exportContext.fillStyle = "#ffffff";
    exportContext.fillRect(0, 0, artwork.width, artwork.height);
    artwork.toBlob((blob) => {
      if (!blob) {
        announce("Could not export this board.");
        return;
      }
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      const title = get("boardHeading").textContent.trim().replace(/[<>:"/\\|?*]/g, "-");
      link.download = (title || "Whiteboard") + ".png";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 3000);
      announce("PNG exported.");
    }, "image/png");
  });

  function connect() {
    socket.auth = { board: document.body.dataset.board, name };
    updateStatus("Connecting…");
    socket.connect();
  }

  get("profile").addEventListener("click", () => {
    get("guestName").value = name;
    nameDialog.showModal();
    get("guestName").select();
  });
  nameDialog.addEventListener("cancel", (event) => {
    if (!name) event.preventDefault();
  });
  get("nameForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = get("guestName");
    const nextName = input.value.trim().replace(/\s+/gu, " ");
    if (!nextName || /[\p{C}]/u.test(nextName)) {
      input.setCustomValidity("Enter a display name using visible characters.");
      input.reportValidity();
      return;
    }
    nameDialog.close();
    if (nextName === name && socket.connected) return;
    name = nextName;
    sessionStorage.setItem("whiteboard-name", name);
    socket.disconnect();
    connect();
  });
  get("guestName").addEventListener("input", (event) => event.target.setCustomValidity(""));

  get("newBoard").addEventListener("click", () => createDialog.showModal());
  get("closeCreate").addEventListener("click", () => createDialog.close());
  get("createForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const input = get("boardTitle");
    try {
      const response = await fetch("/api/boards", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: input.value }),
      });
      const data = await response.json();
      if (!response.ok) {
        input.setCustomValidity(data.error || "Could not create the board.");
        input.reportValidity();
        return;
      }
      window.location.assign(data.url);
    } catch {
      input.setCustomValidity("Could not connect to create the board. Edit the title and retry.");
      input.reportValidity();
    } finally {
      button.disabled = false;
    }
  });
  get("boardTitle").addEventListener("input", (event) => event.target.setCustomValidity(""));

  get("share").addEventListener("click", () => {
    get("shareUrl").value = window.location.origin + window.location.pathname;
    get("copyLink").textContent = "Copy link";
    shareDialog.showModal();
    get("shareUrl").select();
  });
  get("closeShare").addEventListener("click", () => shareDialog.close());
  get("copyLink").addEventListener("click", async () => {
    const url = get("shareUrl");
    try {
      await navigator.clipboard.writeText(url.value);
      get("copyLink").textContent = "Copied";
    } catch {
      url.focus();
      url.select();
      get("copyLink").textContent = "Select and copy";
    }
  });

  socket.on("board_history", (segments) => {
    history = segments;
    redraw();
    synced = true;
    updateStatus();
  });
  socket.on("draw_segment", (segment) => {
    history.push(segment);
    paint(ctx, segment);
  });
  socket.on("stroke_undone", (group) => {
    history = history.filter((segment) => segment.stroke_group !== group);
    redraw();
  });
  socket.on("board_cleared", () => {
    history = [];
    stopDrawing();
    redraw();
  });
  socket.on("board_error", ({ message }) => {
    stopDrawing();
    announce(message);
  });
  socket.on("presence", updateRoster);
  socket.on("cursor_move", showCursor);
  socket.on("cursor_hidden", (artist) => {
    cursors.get(artist)?.remove();
    cursors.delete(artist);
  });
  socket.on("connect", () => updateStatus());
  socket.on("connect_error", () => {
    updateStatus(socket.active ? "Server unavailable · retrying…" : "Could not join · check your name");
  });
  socket.on("disconnect", () => {
    synced = false;
    stopDrawing();
    hideCursor();
    cursors.clear();
    cursorLayer.replaceChildren();
    roster.replaceChildren();
    updateStatus("Disconnected · reconnecting…");
  });

  updateStatus("Choose a name to join");
  if (name) connect();
  else nameDialog.showModal();
}
