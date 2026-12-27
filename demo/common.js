// Helpers shared by the guided tour and the "your own numbers" page.
const $ = id => document.getElementById(id);
const DAYS = 365 / 12;
const count = n => n >= 1e9 ? Number((n / 1e9).toPrecision(2)) + " billion" : n >= 1e6 ? Number((n / 1e6).toPrecision(2)) + " million" : Number(n.toPrecision(2)).toLocaleString("en");
const time = v => v < 1 ? "under 1 millisecond" : v < 100 ? Number(v.toPrecision(2)) + " milliseconds" : Number((v / 1000).toPrecision(2)) + (v >= 950 && v < 1050 ? " second" : " seconds");
const about = v => v < 1 ? time(v) : "about " + time(v);
const at = (r, day) => { const i = Math.max(1, r.points.findIndex(p => p[0] >= day)), a = r.points[i - 1], b = r.points[i]; return a[1] + (b[1] - a[1]) * (day - a[0]) / (b[0] - a[0]); };
// The two pages start from the same made-up apps.
const EXAMPLES = {
  shop: { thing: "orders", rows: 1000000, growth: 10, page: "search", now: 250, limit: "1000", indexed: false },
  chat: { thing: "messages", rows: 5000000, growth: 12, page: "search", now: 400, limit: "1000", indexed: false },
  school: { thing: "attendance records", rows: 500000, growth: 9, page: "search", now: 200, limit: "1000", indexed: false },
};
