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
      const noHomework = /no (current )?homework/i.test(text);
      if (mode === "overview") {
        const cards = Array.from(document.querySelectorAll("a[href]"))
          .filter(a => /\/v1\/(maths|reader|science)$/.test(new URL(a.href).pathname));
        return cards.length > 0 && cards.every(a =>
          /Current homework:\s*\d+(?:\.\d+)?%/i.test(a.innerText) ||
          /no (current )?homework/i.test(a.innerText));
      }
      if (mode === "reader") {
        return !document.querySelector('[aria-label="Loading"]') &&
          (noHomework || (/Due date:\s*(?:\d{1,2}\s+[A-Za-z]+|[A-Za-z]+\s+\d{1,2})/.test(text)));
      }
      if (mode === "assignment") {
        return /Due:/.test(text) && /\d+%/.test(text);
      }
      return (noHomework || /Current Homework[\s\S]*Due:[\s\S]*\d+%/.test(text));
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
      const assignmentLinks = new Map();
      if (mode === "maths" || mode === "science") {
        for (const link of document.querySelectorAll("a[href]")) {
          const path = new URL(link.href).pathname;
          if (path.startsWith(`/v1/${mode}/`) && path.split("/").length === 4) {
            assignmentLinks.set(path, link);
          }
        }
      }
      // If several links are visible, their roles need verified portal markup.
      const current = assignmentLinks.size === 1 ? assignmentLinks.values().next().value : null;
      const assignment = current ? new URL(current.href) : null;
      const books = mode === "reader" ? Array.from(document.querySelectorAll("h3")).map(heading => {
        const metadata = heading.parentElement.parentElement;
        const percent = heading.parentElement.innerText.match(/(\d+(?:\.\d+)?)%/);
        const author = metadata.innerText.match(/(?:^|\n)By\s+([^\n]+)/);
        return {title: heading.innerText, author: author ? author[1] : null,
          progress: percent ? Number(percent[1]) : null, description: null};
      }) : [];
      return {
        text,
        labels: Array.from(document.querySelectorAll("[aria-label], [title]"))
          .map(el => el.getAttribute("aria-label") || el.getAttribute("title"))
          .filter(Boolean),
        books,
        current_book: books[0] || null,
        assignment_id: assignment ? assignment.pathname.split("/").pop() : null,
        assignment_url: current ? current.href : null
      };
    }, context.mode),
    deadline(null, 2500)
  ]);
  if (data && context.mode === "reader" && data.current_book) {
    // Summary is a read-only dialog on the same page. Keep homework usable if
    // the optional summary fails to open after a portal layout change.
    try {
      const clicked = await page.evaluate(() => {
        const summary = Array.from(document.querySelectorAll("span"))
          .find(el => el.textContent.trim() === "Read a summary");
        if (summary) summary.click();
        return Boolean(summary);
      });
      if (clicked) {
        await page.waitForSelector('[role="dialog"]', {timeout: 2000});
        data.current_book.description = await page.evaluate(() => {
          const dialog = document.querySelector('[role="dialog"]');
          const id = dialog?.getAttribute("aria-describedby");
          return id ? document.getElementById(id)?.innerText.trim() || null : null;
        });
      }
    } catch (_) { /* Optional book metadata stays unknown. */ }
  }
  return {data: data ? {ok: true, data} : {ok: false, error: "The browser stopped responding"}, type: "application/json"};
};
