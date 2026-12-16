(() => {
  const selector = "[data-answer-part]";
  let part = document.querySelector(selector);

  async function refresh() {
    try {
      const response = await fetch(part.dataset.answerPart, {headers: {"X-PV-Passive": "1"}});
      if (response.status !== 200 || response.redirected) {
        window.location.reload();
        return;
      }
      const html = new DOMParser().parseFromString(await response.text(), "text/html");
      const updated = html.querySelector(selector);
      if (!updated) {
        window.location.reload();
        return;
      }
      const stopFocused = part.contains(document.activeElement) && document.activeElement.matches("button");
      part.replaceWith(updated);
      part = updated;
      if (stopFocused) part.querySelector("button[type=submit], [data-next-question]")?.focus({preventScroll: true});
    } catch {
      // A dropped connection can recover before the next passive poll.
    }
    if (part.dataset.running === "true") setTimeout(refresh, 2000);
  }

  if (part?.dataset.running === "true") setTimeout(refresh, 2000);
})();
