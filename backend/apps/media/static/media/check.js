(() => {
  // Nothing here is a click of the owner, so no request may keep the PIN open.
  const PASSIVE = {headers: {"X-PV-Passive": "1"}};
  const selector = "#media-check";
  const number = new Intl.NumberFormat("vi-VN");
  let part = document.querySelector(selector);

  async function showAgain() {
    const response = await fetch(window.location.pathname, PASSIVE);
    const html = new DOMParser().parseFromString(await response.text(), "text/html");
    const updated = html.querySelector(selector);
    if (response.status !== 200 || response.redirected || !updated) {
      window.location.reload();
      return;
    }
    // The PIN was opened or closed in another tab. This document has not the idle guard of the
    // other mode, so names of NSFW entries put into it would stay: only a whole page may show them.
    if (
      updated.dataset.mode !== part.dataset.mode ||
      updated.dataset.checkAddress !== part.dataset.checkAddress
    ) {
      window.location.reload();
      return;
    }
    part.replaceWith(updated);
    part = updated;
  }

  async function ask() {
    try {
      const response = await fetch(part.dataset.checkAddress, PASSIVE);
      if (response.status !== 200 || response.redirected) {
        window.location.reload(); // logged out, or the PIN has ended
        return;
      }
      const {state, checked, total} = await response.json();
      if (state !== part.dataset.workState) {
        await showAgain();
      } else if (total !== null) {
        part.querySelector("[data-work]").textContent =
          `${part.dataset.workLabel}: ${number.format(checked)} trên ${number.format(total)} ảnh.`;
      }
    } catch {
      // A dropped connection can recover before the next question.
    }
    askLater();
  }

  function askLater() {
    if (part.querySelector("[data-work]")) setTimeout(ask, 2000);
  }

  if (part) askLater();
})();
