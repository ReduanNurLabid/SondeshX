"""
The language of a Reel: Bangla ("bn", the default and what automatic Reels use) or English
("en", chosen by the team on Telegram). story["_lang"] carries the choice through rendering
and posting. The English text is the story's own, fact-checked together with the Bangla.
"""
from datetime import datetime, timedelta, timezone

LANGUAGES = {"bn": "বাংলা", "en": "English"}
WORDS = {
    "bn": {"source": "সূত্র", "photo": "ছবি", "video": "ভিডিও", "collected": "সংগৃহীত", "news": "খবর",
           "question": "এ বিষয়ে আপনার মতামত কী? কমেন্টে জানান।", "link": "পুরো খবরের লিংক কমেন্টে 👇",
           "ig_link": "পুরো খবর পড়ুন sondesh.web.app এ (লিংক প্রোফাইলে) 👆",
           "full": "পুরো খবর",
           "comment": "📰 পুরো খবর পড়ুন সন্দেশ এক্সপ্রেসে:"},
    "en": {"source": "Source", "photo": "Photo", "video": "Video", "collected": "Collected", "news": "News",
           "question": "What do you think? Tell us in the comments.", "link": "Full story link in the comments 👇",
           "ig_link": "Read the full story at sondesh.web.app (link in profile) 👆",
           "full": "Full story",
           "comment": "📰 Read the full story on Sondesh Express:"},
}
OUTLETS = {"প্রথম আলো": "Prothom Alo", "প্রথম আলো রাজনীতি": "Prothom Alo", "ইত্তেফাক": "The Daily Ittefaq",
           "BBC News বাংলা": "BBC News Bangla", "DW বাংলা": "DW Bangla"}



def of(story: dict) -> str:
    return "en" if story.get("_lang") == "en" else "bn"


def word(story: dict, key: str) -> str:
    return WORDS[of(story)][key]


def field(story: dict, name: str):
    """A text of the story in the Reel's language: field(story, "title") -> title_bn or title_en."""
    return (story.get("daily_buzz") or {}).get(f"{name}_{of(story)}")


def has_english(story: dict) -> bool:
    buzz = story.get("daily_buzz") or {}
    return bool(buzz.get("title_en")) and len([b for b in buzz.get("bullets_en") or [] if b]) >= 2


def outlet(story: dict, name: str) -> str:
    return OUTLETS.get(name, name) if of(story) == "en" else name


def date_en(when: datetime) -> str:
    local = when.astimezone(timezone(timedelta(hours=6)))
    return f"{local.day} {local.strftime('%B %Y')}"
