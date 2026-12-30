// Bài mới: opening an article by its headline marks it read. The browser opens the link by
// itself; the mark is sent beside it. When sending fails the row gets no ✓ and stays unread.
// A picture its site does not give is hidden instead of showing the sign of a broken one.
(() => {
  async function markRead(row) {
    const response = await fetch("/api/feed/items/read", {
      method: "POST",
      keepalive: true,
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": document.querySelector('input[name="csrfmiddlewaretoken"]').value,
      },
      body: JSON.stringify({
        item_ids: [row.querySelector('input[name="_selected_action"]').value],
        read: true,
      }),
    });
    if (response.ok) row.querySelector(".field-read_mark").textContent = "✓";
  }

  function opened(event) {
    const link = event.target.closest("#result_list .field-article_title a");
    if (link) markRead(link.closest("tr"));
  }

  document.addEventListener("click", opened);
  document.addEventListener("auxclick", (event) => {
    if (event.button === 1) opened(event); // the middle button; the right one opens a menu
  });
  document.addEventListener(
    "error",
    (event) => {
      const shown = event.target;
      if (shown instanceof Element && shown.matches("#result_list .field-picture img")) {
        shown.hidden = true;
      }
    },
    true, // the event of an image does not bubble, so it is caught on its way down
  );
})();
