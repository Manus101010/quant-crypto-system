// Picks the day's biggest movers from Bybit's own list. Public market data only.
type Dict = Record<string, any>;
export const MIN_TURNOVER = 5_000_000;   // 24h USDT on Bybit itself: thinner coins slip too much
// Coin perps only: USDT, trading now, no dated futures, no stocks, metals or pre listings.
export function coins(instruments: Dict[]): Set<string> {
  return new Set(instruments.filter((i) => i.quoteCoin === "USDT" && i.status === "Trading" && i.contractType === "LinearPerpetual" && !i.isPreListing && !/stock|etf|commod|metal|forex|index/i.test(i.symbolType ?? "")).map((i) => i.symbol));
}
export function pick(tickers: Dict[], ok: Set<string>, n: number, floor = MIN_TURNOVER) {
  const all = tickers.filter((t) => ok.has(t.symbol) && +t.turnover24h >= floor && +t.lastPrice > 0)
    .map((t) => ({ base: t.symbol.replace(/USDT$/, ""), symbol: t.symbol, pct: 100 * +t.price24hPcnt, qv: +t.turnover24h, last: +t.lastPrice, funding: +t.fundingRate || 0 }))
    .sort((a, b) => b.pct - a.pct);
  return { seen: all.length, rows: [...all.filter((r) => r.pct > 0).slice(0, n), ...all.filter((r) => r.pct < 0).slice(-n).reverse()] };
}
// Oldest first, newest (still forming) bar kept last: [time ms, open, high, low, close, turnover]
export const candles = (list: string[][]) => list.map((k) => [+k[0], +k[1], +k[2], +k[3], +k[4], Math.round(+k[6])]).sort((a, b) => a[0] - b[0]);
export async function pool<T, R>(items: T[], size: number, f: (x: T) => Promise<R>): Promise<R[]> {
  const out: R[] = []; let i = 0;
  await Promise.all(Array.from({ length: size }, async () => { while (i < items.length) { const k = i++; out[k] = await f(items[k]); } }));
  return out;
}
