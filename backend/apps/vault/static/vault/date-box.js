// A click on a date box opens Django's calendar, through the button Django puts right after the
// box. The button is looked up at the click, so the order in which the scripts load does not
// matter; until it is there, the box is an ordinary one to type in. Tab into it opens nothing.
(() => {
  // The day as the calendar reads it, dd/mm/yyyy; "" when the text is not a real day.
  function calendarText(typed) {
    const text = typed.trim();
    let parts = [];
    if (/^\d{4}-\d{1,2}-\d{1,2}$/.test(text)) parts = text.split("-").reverse();
    else if (/^\d{1,2}([/-])\d{1,2}\1\d{4}$/.test(text)) parts = text.split(/[/-]/);
    const [day, month, year] = parts.map(Number);
    const date = new Date(year, month - 1, day); // 31/02 becomes 3 March, so compare the parts
    const real =
      date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day;
    return real ? parts.map((part) => part.padStart(2, "0")).join("/") : "";
  }

  document.addEventListener("click", (event) => {
    if (!event.target.matches("input.vDateField")) return;
    event.target.nextElementSibling?.querySelector("button")?.click();
  });

  // Django's calendar makes a day of any text: 5/12/26 opens December 1926 with the 5 marked. So
  // the box holds a text it reads while it opens, and then again what was typed. This runs on the
  // way down, before Django's own listener, for the button and for the click on the box above.
  document.addEventListener(
    "click",
    (event) => {
      const box = event.target.closest(".datetimeshortcuts button")?.parentNode.previousElementSibling;
      if (!box?.matches("input.vDateField")) return;
      const typed = box.value;
      box.value = calendarText(typed);
      setTimeout(() => {
        box.value = typed; // not a microtask: it would run between the two listeners
      }, 0);
    },
    true,
  );
})();
