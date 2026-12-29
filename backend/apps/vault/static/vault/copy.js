(() => {
  const COPIED_MS = 1500;
  const FAILED_MS = 6000;

  async function copyTarget(target) {
    const text = "value" in target ? target.value : target.textContent || "";
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        // Browser denied clipboard access; fall back to selecting the text box.
      }
    }
    if (typeof target.select !== "function") {
      return false;
    }
    target.focus({preventScroll: true});
    target.select();
    try {
      return document.execCommand("copy") === true;
    } catch {
      return false;
    }
  }

  for (const button of document.querySelectorAll("[data-copy-target]")) {
    const original = button.textContent;
    let timer = null;

    const showLabel = (label, durationMs) => {
      if (!label) return;
      button.textContent = label;
      clearTimeout(timer);
      timer = setTimeout(() => {
        button.textContent = original;
        timer = null;
      }, durationMs);
    };

    button.addEventListener("click", async () => {
      const target = document.getElementById(button.dataset.copyTarget || "");
      if (!target) return;
      if (await copyTarget(target)) {
        showLabel(button.dataset.copiedLabel, COPIED_MS);
      } else {
        showLabel(button.dataset.copyFailedLabel, FAILED_MS);
      }
    });
  }
})();
