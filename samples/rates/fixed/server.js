// Converts a price with a rate from an upstream service (RATES_URL).
const http = require("node:http");

function fetchRate(currency, done) {
  http.get(`${process.env.RATES_URL}/${currency}`, (answer) => {
    let text = "";
    answer.on("data", (chunk) => (text += chunk));
    answer.on("end", () => done(JSON.parse(text)));
  });
}

function send(response, status, body) {
  response.writeHead(status, { "Content-Type": "application/json" });
  response.end(JSON.stringify(body));
}

const server = http.createServer((request, response) => {
  const url = new URL(request.url, "http://localhost");
  if (url.pathname === "/health") return send(response, 200, { ok: true });
  if (url.pathname !== "/price") return send(response, 404, { error: "no such page" });

  fetchRate(url.searchParams.get("currency"), (answer) => {
    if (typeof answer.rate !== "number") return send(response, 502, { error: "no rate" });
    const rate = Number(answer.rate.toFixed(4));
    const price = rate * Number(url.searchParams.get("amount"));
    send(response, 200, { price: price.toFixed(2) });
  });
});

server.listen(Number(process.env.PORT), "127.0.0.1");
