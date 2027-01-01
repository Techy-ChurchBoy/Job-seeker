// Forwards dashboard requests to the bot's server on Render, keeping cookies and redirects intact.
// Set RENDER_URL in Vercel to your Render web service address (https://...onrender.com).
const BACKEND = (process.env.RENDER_URL || "").replace(/\/$/, "");
const DROP_REQUEST = ["host", "connection", "content-length", "x-forwarded-host"];
const DROP_RESPONSE = ["set-cookie", "content-encoding", "transfer-encoding", "content-length", "connection"];

module.exports = async (req, res) => {
  if (!BACKEND) {
    res.status(500).json({ error: "RENDER_URL is not set in Vercel." });
    return;
  }
  const url = new URL(req.url, "https://site.invalid");
  const path = url.searchParams.get("p") || "/";
  url.searchParams.delete("p");
  const query = url.searchParams.toString();
  const target = BACKEND + path + (query ? "?" + query : "");

  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const body = chunks.length ? Buffer.concat(chunks) : undefined;

  const headers = {};
  for (const [key, value] of Object.entries(req.headers)) {
    if (!DROP_REQUEST.includes(key.toLowerCase())) headers[key] = value;
  }

  const upstream = await fetch(target, {
    method: req.method,
    headers,
    body: ["GET", "HEAD"].includes(req.method) ? undefined : body,
    redirect: "manual",
  });

  res.statusCode = upstream.status;
  const cookies = upstream.headers.getSetCookie ? upstream.headers.getSetCookie() : [];
  if (cookies.length) res.setHeader("set-cookie", cookies);
  upstream.headers.forEach((value, key) => {
    if (!DROP_RESPONSE.includes(key.toLowerCase())) res.setHeader(key, value);
  });
  res.end(Buffer.from(await upstream.arrayBuffer()));
};
