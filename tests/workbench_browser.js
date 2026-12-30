// Check the rendered interface, including evidence changes that cannot be seen in a static screenshot.
(() => {
  const get = id => document.getElementById(id);
  let checks = 0;
  function check(ok, reason) {
    if (!ok) throw Error(reason);
    checks++;
  }
  function search(id) {
    get("search").value = id;
    get("search").dispatchEvent(new Event("input"));
  }
  const count = id => get(id).rows.length;
  const text = id => get(id).textContent;
  const result = document.createElement("output");
  try {
    check(document.documentElement.scrollWidth <= innerWidth, "queue overflow");
    check(getComputedStyle(get("metrics")).display === "grid", "missing styles");
    check(count("roster") === 10 && text("vehicle").includes("900186"), "initial 5%");
    check(get("sensor").options.length === 105 && count("history") === 3, "readings");
    check(get("graph").querySelectorAll("circle").length === 3, "trend");
    get("gaps").click();
    check(count("roster") === 8 && text("vehicle").includes("900150"), "gaps");
    get("missing").querySelector("button").click();
    check(text("field") === "167_3" && get("history").rows[0].cells[1].textContent === "缺失", "missing");
    check(text("source").includes("第 12 行") && text("history").includes("361"), "evidence");
    get("original").click();
    check(text("field") === "167_3", "keep sensor across version switch");
    get("revised").click();
    get("moved").click();
    check(count("roster") === 22, "moves");
    get("arrived").click();
    check(count("roster") === 6, "arrivals");
    get("all").click();
    check(count("roster") === 200, "all");
    search("900001");
    check(count("roster") === 1 && text("comparison").includes("176 → 155"), "search");
    check(text("history").includes("158.9999999999") && text("history").includes("907 · 补传 3"), "precision");
    get("original").click();
    check(count("history") === 1 && !text("history").includes("907"), "old version");
    search("999999");
    check(count("roster") === 0 && get("vehicleInfo").hidden && !get("empty").hidden, "no stale result");
    get("showBatch").click();
    check(!get("batchView").hidden && get("versions").hidden, "batch navigation");
    check(document.documentElement.scrollWidth <= innerWidth, "batch overflow");
    check(count("changes") === 8 && text("account").includes("900 + 4 − 1 条撤销 = 903"), "reconciliation");
    const withdrawn = Array.from(get("changes").rows).find(r => r.cells[0].textContent === "816");
    check(withdrawn.cells[4].textContent === "冲突隔离", "withdrawal");
    withdrawn.querySelector("button").click();
    check(!get("queueView").hidden && text("vehicle").includes("900003"), "drill-down");
    check(count("history") === 2 && !text("history").includes("816"), "retired record hidden");
    get("original").click();
    check(count("history") === 3 && text("history").includes("816"), "old record retained");
    result.textContent = "PASS " + checks + " checks at " + innerWidth + "px";
  } catch (err) {
    result.textContent = "FAIL " + checks + " " + err.message;
  }
  document.body.replaceChildren(result);
})();
