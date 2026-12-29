(() => {
  const content = document.querySelector(".reader-html[data-page-id]");
  if (!content) return;

  const pageLink = /^(?:([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})(?:#(h-\d+))?|#(h-\d+))$/i;
  const passive = {headers: {"X-PV-Passive": "1"}};
  const cache = new Map();
  const box = document.createElement("aside");
  box.className = "reader-preview reader-html";
  box.hidden = true;
  document.body.append(box);
  let active, opening, closing;

  function close() {
    clearTimeout(opening);
    clearTimeout(closing);
    active = null;
    box.hidden = true;
    box.replaceChildren();
  }

  function scheduleClose(event) {
    if (box.contains(event.relatedTarget) || active?.link.contains(event.relatedTarget)) return;
    if (box.hidden) {
      close();
      return;
    }
    clearTimeout(closing);
    closing = setTimeout(close, 300);
  }

  async function show(selection) {
    const {link, id, heading} = selection;
    if (cache.has(id)) {
      // A lock in another tab can take effect before this tab's idle guard navigates.
      const status = await getJSON(content.dataset.statusUrl);
      if (status?.mode !== "PRIVATE") {
        cache.clear();
        close();
        return;
      }
    } else {
      cache.set(id, getJSON(`/api/reader/pages/${id}`));
    }
    const page = await cache.get(id);
    if (!page) cache.delete(id);
    if (active !== selection || !page) return;

    const title = document.createElement("strong");
    title.textContent = page.title;
    const body = document.createElement("div");
    // The Reader API returns the same sanitised HTML as the admin page.
    body.innerHTML = page.html || "";
    for (const node of body.querySelectorAll("[id]")) node.id = `p-${node.id}`;
    // Headings and footnotes: the open page can have its own with the same number.
    for (const anchor of body.querySelectorAll('a[href^="#"]')) {
      anchor.setAttribute("href", `${id}${anchor.getAttribute("href")}`);
    }
    box.replaceChildren(title, body);
    box.hidden = false;
    const rect = link.getBoundingClientRect();
    box.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - box.offsetWidth - 8))}px`;
    box.style.top = `${Math.max(8, Math.min(rect.bottom, window.innerHeight - box.offsetHeight - 8))}px`;
    const target = heading && body.querySelector(`#p-${heading}`);
    box.scrollTop = target ? target.getBoundingClientRect().top - box.getBoundingClientRect().top : 0;
  }

  function getJSON(url) {
    return fetch(url, passive)
      .then((response) => response.ok ? response.json() : null)
      .catch(() => null);
  }

  function scheduleOpen(link, match, delay) {
    if (active?.link === link && !box.hidden) {
      clearTimeout(closing);
      return;
    }
    close();
    const selection = {link, id: match[1] || content.dataset.pageId, heading: match[2] || match[3]};
    active = selection;
    opening = setTimeout(() => show(selection), delay);
  }

  for (const link of content.querySelectorAll("a.internal-link[href]")) {
    const match = pageLink.exec(link.getAttribute("href"));
    if (!match) continue;
    link.addEventListener("pointerenter", () => scheduleOpen(link, match, 400));
    link.addEventListener("pointerleave", scheduleClose);
    link.addEventListener("focus", () => scheduleOpen(link, match, 0));
    link.addEventListener("blur", (event) => {
      if (active?.link === link && !box.contains(event.relatedTarget)) close();
    });
  }
  box.addEventListener("pointerenter", () => clearTimeout(closing));
  box.addEventListener("pointerleave", scheduleClose);
  box.addEventListener("focusout", (event) => {
    if (!box.contains(event.relatedTarget) && event.relatedTarget !== active?.link) close();
  });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
})();
