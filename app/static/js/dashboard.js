/* Draws the two sales charts from data the server put in the page. */
(function () {
  "use strict";
  const node = document.getElementById("dash-data");
  if (!node) return;
  const data = JSON.parse(node.textContent);
  const note = document.getElementById("chart-note");
  if (!window.Chart) { note.hidden = false; return; }

  function draw(id, series, label) {
    new window.Chart(document.getElementById(id), {
      type: "bar",
      data: { labels: series.labels,
              datasets: [{ label: label, data: series.values,
                           backgroundColor: "#1f5e4b", borderRadius: 4 }] },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: function (c) {
            return data.currency + " " + Number(c.parsed.y).toLocaleString("en-US",
              { minimumFractionDigits: 0, maximumFractionDigits: 2 });
          } } },
        },
        scales: { y: { beginAtZero: true,
                       ticks: { callback: function (v) { return Number(v).toLocaleString("en-US"); } } } },
      },
    });
  }
  draw("chart-daily", data.daily, "Sales per day");
  draw("chart-monthly", data.monthly, "Sales per month");
})();