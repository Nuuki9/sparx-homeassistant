/* Browserless v1 function. The service creates and closes its own browser session. */
module.exports = async ({page, context}) => {
  await page.emulateTimezone("Europe/London");
  const deadline = (value, milliseconds) => new Promise(resolve => setTimeout(() => resolve(value), milliseconds));
  const navigation = await Promise.race([
    page.goto(context.url, {waitUntil: "domcontentloaded", timeout: 12000})
      .then(response => ({status: response.status()}))
      .catch(() => ({status: null})),
    deadline({status: null}, 14000)
  ]);

  const ready = await Promise.race([
    page.waitForFunction(mode => {
      const text = document.body ? document.body.innerText : "";
      if (mode === "overview") {
        const cards = Array.from(document.querySelectorAll("a[href]"))
          .filter(a => /\/v1\/(maths|reader|science)$/.test(new URL(a.href).pathname));
        return cards.length > 0 && cards.every(a =>
          /Current homework:\s*\d+(?:\.\d+)?%/i.test(a.innerText) ||
          /no (current )?homework/i.test(a.innerText));
      }
      if (mode === "reader") {
        return /Due date:\s*(?:\d{1,2}\s+[A-Za-z]+|[A-Za-z]+\s+\d{1,2})/.test(text) && /Completion:\s*[\d,]+\s*\/\s*[\d,]+\s*SRP/.test(text);
      }
      if (mode === "assignment") {
        return /Due:/.test(text) && /\d+%/.test(text);
      }
      return /Current Homework[\s\S]*Due:[\s\S]*\d+%/.test(text);
    }, {timeout: 9000}, context.mode).then(() => true).catch(() => false),
    deadline(false, 9500)
  ]);

  if (!ready) {
    return {data: {ok: false, error: "The Sparx page did not finish loading. The link may have expired or the browser may have encountered a challenge."}, type: "application/json"};
  }

  const data = await Promise.race([
    page.evaluate(mode => {
      const text = document.body.innerText;
      if (mode === "overview") {
        const records = Array.from(document.querySelectorAll("a[href]"))
          .filter(a => /\/v1\/(maths|reader|science)$/.test(new URL(a.href).pathname))
          .map(a => {
            const url = new URL(a.href);
            const progress = a.innerText.match(/Current homework:\s*(\d+(?:\.\d+)?)%/i);
            return {product: url.pathname.split("/").pop(), progress: progress ? Number(progress[1]) : null,
              summary_text: a.innerText, subject_url: a.href};
          });
        return {child: document.querySelector("h2")?.innerText || "Student", records};
      }
      const current = Array.from(document.querySelectorAll("a[href]"))
        .find(a => /^\/v1\/(maths|science)\/[^/]+$/.test(new URL(a.href).pathname));
      const assignment = current ? new URL(current.href) : null;
      return {
        text,
        labels: Array.from(document.querySelectorAll("[aria-label], [title]"))
          .map(el => el.getAttribute("aria-label") || el.getAttribute("title"))
          .filter(Boolean),
        books: Array.from(document.querySelectorAll("h3")).map(heading => ({
          title: heading.innerText,
          text: heading.parentElement.innerText
        })).filter(book => !/^(Current|Previous) Homework$/.test(book.title)),
        assignment_id: assignment ? assignment.pathname.split("/").pop() : null,
        assignment_url: current ? current.href : null
      };
    }, context.mode),
    deadline(null, 2500)
  ]);
  return {data: data ? {ok: true, data} : {ok: false, error: "The browser stopped responding"}, type: "application/json"};
};
