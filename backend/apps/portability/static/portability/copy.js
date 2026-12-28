(() => {
  for (const button of document.querySelectorAll("[data-copy-target]")) {
    const original = button.textContent;
    let timer = null;
    button.addEventListener("click", async () => {
      const target = document.getElementById(button.dataset.copyTarget || "");
      if (!target) return;
      const text = "value" in target ? target.value : target.textContent || "";
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else if ("select" in target) {
          target.select();
          document.execCommand("copy");
        }
        button.textContent = button.dataset.copiedLabel || "Đã chép";
        clearTimeout(timer);
        timer = setTimeout(() => {
          button.textContent = original;
        }, 1500);
      } catch {
        // Without clipboard access, the owner can still select and copy the text box directly.
      }
    });
  }
})();
