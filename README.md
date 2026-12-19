# Nifty 500 Screener

Scans all Nifty 500 stocks every evening (after the market closes) and shows up to 5 ideas each for a
1-day, 1-week and 1-month horizon, with entry, stop loss, target, risk-reward, chance of reaching the target,
a 1 to 5 star rating, expected date and position size. It only suggests; it never trades.
Free to run: GitHub Actions does the work and GitHub Pages shows the app.

## One-time setup (about 15 minutes)

1. Create a free account at github.com and sign in.
2. Press **+** (top right) > **New repository**. Name it `screener`. Choose **Public** (free GitHub Pages needs
   a public repository, so your daily picks will be visible to anyone who finds the link). Press **Create repository**.
3. Press **uploading an existing file**. Unzip the project on your computer and drag in the folders
   `engine`, `config`, `docs` and the files `requirements.txt` and `README.md`. Press **Commit changes**.
4. Add the scheduler file: **Add file > Create new file**. In the name box type `.github/workflows/daily.yml`
   (typing the slashes creates the folders). Paste the contents of `.github/workflows/daily.yml` from the zip. Press **Commit changes**.
5. Open **Settings > Actions > General**, scroll to **Workflow permissions**, choose **Read and write permissions**, press **Save**.
6. Open **Settings > Pages**. Under **Build and deployment** choose **Deploy from a branch**, branch `main`, folder `/docs`, press **Save**.
7. Open the **Actions** tab, choose **daily-screen**, press **Run workflow**. The first run takes 10 to 20 minutes.
8. When it turns green, open `https://YOUR-USERNAME.github.io/screener/` on your phone.

## Install on your Android home screen

Open the link in Chrome, tap the **⋮** menu, then **Install app** (or **Add to Home screen**). It opens like a normal app.
It also works in any laptop browser.

## What happens every evening (18:00 IST, Monday to Friday)

1. Downloads about 3 years of daily prices for every Nifty 500 stock (5 years when re-running past days).
2. Reads the chart on the horizon's own timeframe: daily chart for 1-day picks, weekly chart for 1-week picks, monthly chart
   for 1-month picks. Swing highs and lows give support and resistance, and Fibonacci retracement and extension levels of the latest
   swing leg are added. Nearby levels are merged.
3. Builds each trade from those levels. Stop: just beyond the nearest support (buy) or resistance (sell). Targets: the next chart levels
   that give a reward of at least twice the risk (up to three targets per stock). Entry: a break of the signal candle on the daily chart
   (buy above its high, sell below its low) within a few days, with candlestick patterns (hammer, engulfing, morning star and others) as
   part of the score.
4. Backtests every setup on all stocks and days, including costs. The last 120 trading days are held back as an unseen test period.
   Each stock is scored, and the chance of reaching each target is read from similar past setups.
5. One list per horizon, buy and sell together, in three groups. **Qualified**: at least one target shows an edge over the break-even
   chance, a positive expected return after costs, and enough similar past cases. **Best available**: if fewer than two stocks qualify on
   a side, the best-ranked remaining ones are listed so you always have at least two buy ideas and two sell ideas (low stars mean weak
   confidence). **Just missed**: the next candidates, for study. Each stock appears once, with all its targets and the largest upside it
   qualifies for. The "Reaches at least" buttons filter by that upside.
   **Indices**: Nifty 50, Nifty Bank and Sensex are analysed on every horizon with a smaller reward target (1:1.5 instead of 1:2). They
   are shown in their own section. Trade them through index futures or an index ETF. Their probabilities come from the stock model.
6. Monthly buy picks must also pass a fundamentals check (ROE, debt, earnings and revenue growth, P/E). Stocks with a daily traded
   value below about ₹2 crore are skipped.
7. Re-weights the 14 indicators slowly (10% per day, training period only), scores previous predictions (hit, stop, or no entry),
   tags likely causes of misses, and attaches news headlines.
8. Saves the day so you can look back at it.

## Backtest and looking back at past days

- The **Results** tab shows how the listed picks turned out over all saved days: share that touched the target first, share that touched
  the stop first, share that touched neither (closed at the end of the holding period), average and total return per trade after costs,
  and the profit or loss if you risked a fixed amount per trade. Choose Picks, Qualified only, Just missed or Indices.
- A trade starts only if the entry level is touched on the next trading day. Then the first of stop, target or the closing price on the
  last holding day decides the result. If one day touches both stop and target, the stop is counted first.
- Use the date box and arrows at the top of the Day, Week and Month tabs to open any saved day. Each pick shows whether the entry was
  touched, and what happened next.
- Past days are re-run using only the data available on each day, so nothing from the future leaks in. Monthly picks on past days use
  technical signals only, because past fundamentals are not available.
- To create the past year: Actions > daily-screen > Run workflow. The first box is already 250 (about one year of trading days). Or
  give a start and end date (YYYY-MM-DD). Up to 260 days per run, about 3 years back at most. A one-year run can take one to two hours.
  Every normal evening run also saves that day automatically.
- Weekends and market holidays have nothing saved.

## Settings

`config/settings.json` (edit on GitHub with the pencil icon): holding days, entry window, chart settings, minimum risk-reward,
required edge, trading cost, liquidity filter, how many picks to list. In the app, **Track record > Settings** sets capital
(default ₹10 lakh) and max loss per trade (default 1%), which size each position.

## Good to know

- Entry is a trigger, not the last close. The backtest assumes you enter only if the trigger is hit, and that if a day's range touches both the stop and the target, the stop came first.
- Sell ideas appear only for stocks with futures, and only for the 1-day and 1-week horizons.
- The live track record needs a few weeks of history before it means much. Until then rely on the backtest, with caution.
- Free data can have gaps. If too little data downloads, the run stops without overwriting your results.
- If GitHub pauses the schedule after a long quiet period, press **Run workflow** again.
- This is a research aid, not investment advice.
