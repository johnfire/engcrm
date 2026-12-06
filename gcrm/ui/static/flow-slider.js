// The Contract flow slider on the forecast page (forecast.html). While it moves it names the weeks or
// months the charts will show; when it is let go it loads that window into the page, so the page does
// not jump. Anything that is not a clean load (an error, an expired login, a network failure) falls
// back to the normal form submit. Without this script the form's own button submits.
(() => {
  const pad = (number) => String(number).padStart(2, "0");
  const weekDay = (day) => `${pad(day.getUTCDate())}.${pad(day.getUTCMonth() + 1)}.${day.getUTCFullYear()}`;
  const monthOf = (day) => `${pad(day.getUTCMonth() + 1)}.${day.getUTCFullYear()}`;

  // The same text the server writes: "30.11.2026 – 28.02.2027" by week, "12.2026 – 11.2027" by month.
  function shown(form, back) {
    const { unit, current, count } = form.dataset;
    const [year, month, day] = current.split("-").map(Number);
    if (unit === "week") {
      const first = new Date(Date.UTC(year, month - 1, day - 7 * back));
      const last = new Date(Date.UTC(year, month - 1, day - 7 * back + 7 * Number(count) - 1));
      return `${weekDay(first)} – ${weekDay(last)}`;
    }
    const first = new Date(Date.UTC(year, month - 1 - back, 1));
    const last = new Date(Date.UTC(year, month - 1 - back + Number(count) - 1, 1));
    return `${monthOf(first)} – ${monthOf(last)}`;
  }

  async function load(form) {
    const url = new URL(form.action, window.location.href);
    url.search = new URLSearchParams(new FormData(form)).toString();
    url.hash = "";
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok || new URL(response.url).pathname.startsWith("/login")) return form.submit();
      const fresh = new DOMParser().parseFromString(await response.text(), "text/html").getElementById("contract-flow");
      const section = document.getElementById("contract-flow");
      if (!fresh || !section) return form.submit();
      section.replaceWith(fresh);
      window.history.replaceState(null, "", `${url.pathname}${url.search}#contract-flow`);
      const again = fresh.querySelector("form[data-flow-slider]");
      if (again) {
        setUp(again);
        again.querySelector("input[type=range]").focus();
      }
    } catch (error) {
      form.submit();
    }
  }

  function setUp(form) {
    const slider = form.querySelector("input[type=range]");
    const output = form.querySelector("output");
    const button = form.querySelector("button[type=submit]");
    if (!slider || !output) return;
    if (button) button.hidden = true;
    let waiting;
    slider.addEventListener("input", () => {
      const text = shown(form, Number(slider.value));
      output.value = text;
      slider.setAttribute("aria-valuetext", text);
    });
    slider.addEventListener("change", () => {          // once per release; arrow keys are gathered up
      window.clearTimeout(waiting);
      waiting = window.setTimeout(() => load(form), 250);
    });
  }

  document.querySelectorAll("form[data-flow-slider]").forEach(setUp);
})();
