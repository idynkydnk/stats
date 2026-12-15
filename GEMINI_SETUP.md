# AI Setup Guide (OpenAI + Gemini)

The website and iPhone app require `OPENAI_API_KEY` on the server. GPT-6.3 Astra
writes recaps, separates writing and illustration instructions, reviews pictures,
and directs the Responses API image tool. GPT Image models draw and edit the pictures.

## OpenAI setup

### 1. Get an API key

1. Go to https://platform.openai.com/api-keys
2. Create a secret key
3. Ensure the org can use GPT Image models (organization verification may be required)

### 2. Set environment variables

**macOS/Linux:**
```bash
export OPENAI_API_KEY="sk-..."
# Optional overrides:
# export OPENAI_TEXT_MODEL="gpt-6.3-astra"
# export OPENAI_RESPONSES_MODEL="gpt-6.3-astra"
# export OPENAI_IMAGE_MODEL="gpt-image-2"
# export OPENAI_RECAP_IMAGE_MODEL="gpt-image-2.6-sunburst"
# export OPENAI_IMAGE_QUALITY="high"
```

**PythonAnywhere (WSGI):**
```python
import os
os.environ['OPENAI_API_KEY'] = 'sk-...'
```

For local development, you can put these values in `.env` (see `.env.example`).
The web app and AI worker use `gpt-6.3-astra` by default. If you previously
set `OPENAI_TEXT_MODEL` or `OPENAI_RESPONSES_MODEL`, remove the old overrides
or update them to `gpt-6.3-astra`. When unset, `OPENAI_RESPONSES_MODEL` follows
`OPENAI_TEXT_MODEL`. Restart both processes after changing these settings.

### 3. Cost note

OpenAI charges per token and per image. Recap reference edits use
`OPENAI_RECAP_IMAGE_MODEL` directly. Other reference-based pictures use the
Responses image tool with `OPENAI_IMAGE_MODEL`. If generation falls back to
the Images edits endpoint, it keeps the same image model.

Recaps and flyers use the uploaded face photo for facial likeness and the saved
AI character for styling, props, and companions. When both exist, they are sent
as one labeled pair per player, with a 768-pixel panel for each source. Missing
face photos fall back to the saved character. Players with only signature looks
still receive an invented appearance.

Recap corrections retain the original player references. A correction that
improves the requested scene details also receives a separate vision review for
likeness before replacing the original. A failed, uncertain, or negative likeness
review keeps the original picture. This adds one text/vision request when a
correction would otherwise be accepted; it does not generate another image.
These instructions and reviews improve reference handling but cannot guarantee
an exact face match. Existing pictures are unchanged until remade.

### 4. Test a recap

Sign in, open `/testing_lab`, and choose a date with games. Select
**Generate AI Summary** to preview a recap without sending an email.

---

## Gemini for legacy standalone scripts

Only standalone scripts can fall back to Gemini. The website and iPhone app
only send AI requests to OpenAI.

### 1. Get Your Free Gemini API Key

1. Go to https://makersuite.google.com/app/apikey
2. Click **"Get API Key"**
3. Click **"Create API key in new project"**
4. Copy your API key (it looks like: `AIzaSy...`)

**That's it!** The API key is completely free with generous limits:
- 60 requests per minute
- 1,500 requests per day
- No credit card required

### 2. Set Environment Variable

**For macOS/Linux (add to ~/.zshrc or ~/.bashrc):**
```bash
export GEMINI_API_KEY="your_api_key_here"
```

Then reload:
```bash
source ~/.zshrc
```

### 3. Install Package

```bash
pip install google-generativeai
```

Or:
```bash
pip install -r requirements.txt
```

## What You Get

The AI will generate fun, engaging summaries like:

> "🏐 What a day at the courts! Kyle dominated the competition, going an 
> impressive 8-2 with a stellar +42 point differential. The closest match 
> of the day saw Aaron & Dan edge out Ryan & Mark 21-19 in a nail-biter. 
> Ben showed up with authority, maintaining a perfect 5-0 record..."

## Cost

**OpenAI:** paid — see platform pricing for chat + GPT Image.

**Gemini:** free tier
- No credit card needed
- 1,500 requests per day
- That's 1,500 daily summaries for free

## Troubleshooting

**"AI API key not configured" error:**
- Set `OPENAI_API_KEY` for the website and iPhone app
- Restart your Flask app after setting the variable

**"API key invalid" error:**
- Check that you copied the entire key
- Make sure there are no extra spaces

**OpenAI image / moderation errors:**
- Complete organization verification for GPT Image models
- Soften prompt language if moderation blocks a request

**Gemini "Quota exceeded" error:**
- You've hit the free daily limit
- Wait until tomorrow, create another API key, or switch to `OPENAI_API_KEY`

## Security Note

Keep your API key private! Don't commit it to GitHub.
