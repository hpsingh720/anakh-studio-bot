# Anakh Studio bot

Your Telegram assistant for Anakh Studio. It's free and runs on GitHub.

**Every week**
1. **Sunday morning:** the bot sends you 3 design ideas on Telegram. Each one has 2 prompts to copy.
2. Paste them into your Gemini app. Reply to the idea with both images (the artwork and the photo).
3. The bot makes the post and asks **Yes / No**.
4. **Yes:** it posts on Instagram by itself on the next free slot (Tue, Thu or Sat at 7:30 pm).
5. Send **/reel** any time. It makes a reel from your latest designs and sends it to you. Add a trending song in Instagram and post it.

Commands: `/ideas` (new designs now) · `/queue` (what's scheduled) · `/reel` · `/help`

The bot checks Telegram every 5 minutes, so replies can take a few minutes.

---

## One-time setup (about 20 minutes)

### 1. Make the Telegram bot
1. In Telegram, open **@BotFather** and send `/newbot`.
2. Name it **Anakh Studio Bot**. Pick a username ending in `bot`.
3. BotFather sends you a **token**. Keep it private.

### 2. Get your Instagram token (for the Anakh Studio account)
1. Go to developers.facebook.com → your app → **Use cases → Customize → API setup**.
2. Under **Generate access tokens**, add the **Anakh Studio** account. Accept the tester invite in Instagram if it asks.
3. Click **Generate token** next to Anakh Studio. Copy the **token** and the **ID number** shown there.

The token lasts about 60 days. If a post fails because of it, the bot tells you on Telegram. Make a new one and update the secret.

### 3. Add the secrets on GitHub
Go to this repo → **Settings → Secrets and variables → Actions → New repository secret**. Add:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the token from BotFather |
| `BOT_PASSWORD` | any password you choose |
| `IG_USER_ID` | Anakh Studio's Instagram user ID |
| `IG_ACCESS_TOKEN` | the Instagram token |

### 4. Switch it on
1. Make sure `bot.yml` sits in the folder `.github/workflows/`. (If you uploaded it to the top level: open it, click the pencil, type `.github/workflows/` in front of its name, and commit.)
2. Open the **Actions** tab. If GitHub asks, click **Enable workflows**.
3. Click **Anakh bot → Run workflow**.
4. In Telegram, open your new bot and send: `/start yourpassword`

Within 5 minutes you'll get your first 3 designs.

### 5. Auto-replies for comments and DMs
Open `META-AUTO-REPLIES.txt` and paste those replies into Meta Business Suite once.

---

## Good to know
- **This repo is public.** Instagram needs a public link to fetch each image, and public repos run on GitHub for free. Your designs appear in the `designs` folder a few days before they post. The bot makes that folder itself. Your tokens stay hidden in Secrets.
- **AI label:** posts are marked "AI info" on Instagram, because the photos are AI-made. You can turn this off with `"aiLabel": false` in `brand.json`.
- **Posting days and time** are in `brand.json`.
- **More ideas:** the list is in `ideas.json`. The bot warns you when it's running low.
- **Fonts** are open-licence (SIL OFL). Their licences are the `OFL-…txt` files.
