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

1. Downloads about 3 years of daily prices for every Nifty 500 stock (Yahoo Finance via yfinance).
2. Scores the previous predictions: did each reach its target or stop? It tags likely causes of misses
   (gap through the stop, market moved against, low volume, no follow-through).
3. Re-weights the 11 indicators from how well each predicted trade outcomes on past data (slowly, 10% per day,
   and only on a training period), so one noisy day cannot rewrite the system.
4. Backtests every setup, including trading costs, and converts each score into a historical chance of
   reaching the target before the stop. The last 120 trading days are held back as an unseen test period.
5. Picks stocks that meet: risk-reward 1:2 or better, chance of at least 40% (45% when the market is weak),
   and positive expected return after costs. If fewer than 5 qualify, you see fewer.
6. Monthly picks must also pass a fundamentals check (ROE, debt, earnings and revenue growth, P/E).
7. Attaches recent news headlines and flags risk words such as probe, downgrade or results.
8. Logs the picks and saves everything for the app.

## Settings

`config/settings.json` (edit on GitHub with the pencil icon): upside target choices, holding days, stop distance
(ATR multiple), minimum risk-reward, trading cost, max picks. In the app, **Track record > Settings** sets capital
(default ₹10 lakh) and max loss per trade (default 1%), which size each position.

## Good to know

- Entry is the last close. The backtest assumes entry at the next open, so skip a trade that opens far from the entry.
- Short ideas appear only for stocks with futures, for 1-day and 1-week horizons.
- The live track record needs a few weeks of history before it means much. Until then rely on the backtest, with caution.
- Free data can have gaps. If too little data downloads, the run stops without overwriting your results.
- If GitHub pauses the schedule after a long quiet period, press **Run workflow** again.
- This is a research aid, not investment advice.
