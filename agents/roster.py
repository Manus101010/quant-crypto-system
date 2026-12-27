"""Who does what, in plain English. Sent when Manus texts "team"."""
FINDERS = {
    "Undertow": "shorts coins that are still dumping (grid)",
    "Tipover": "shorts big gainers that are rolling over (grid)",
    "Tailwind": "goes long on big gainers still running, only when the market allows longs (grid)",
    "Dusk": "shorts coins that ran hard and went quiet, daily chart",
    "Vesper": "the same as Dusk, on the 4 hour chart",
    "Ricochet": "shorts weak coins after a bounce that is fading",
}
OFFICE = {
    "Sentinel": "checks every idea and blocks the risky ones",
    "Herald": "writes the ideas message",
    "Ledger": "grades every idea afterwards, in R",
}
WATCHERS = {
    "Overwatch": "the lead. Reads your open trade every 5 minutes and gives the verdict",
    "Money guard": "checks your P&L every minute and shouts at 10, 15, 20 and 25% down",
}
HELPERS = {
    "Structure": "are the highs and lows breaking against you?",
    "Trend": "is the 15m trend still with you?",
    "1h and 4h": "is the bigger trend still with you?",
    "Candles": "is price being rejected?",
    "Volume and flow": "are buyers or sellers running out?",
    "Bitcoin": "is Bitcoin about to drag your coin?",
    "Strength": "is your coin holding up against Bitcoin?",
    "Grid": "how much of your best profit has gone back?",
    "Overheated": "did you get in late, or is it stretched?",
}


def text() -> str:
    part = lambda title, d: f"<b>{title}</b>\n" + "\n".join(f"• <b>{k}</b>: {v}" for k, v in d.items())
    return "\n\n".join(["👥 <b>Your team</b>", part("Find trades", FINDERS), part("Check and send", OFFICE),
                        part("Watch your open trade", WATCHERS), part("Overwatch's helpers", HELPERS),
                        "<i>None of them can open, change or close a trade.</i>"])
