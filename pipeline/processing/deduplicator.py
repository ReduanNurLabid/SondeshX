import re
from typing import List, Set, Optional
from pipeline.models import RawArticle
from pipeline.config import INTEREST_CATEGORIES, CANONICAL_ENTITIES
from pipeline.processing.scoring import is_article_relevant_to_bd, compute_base_importance, compute_time_decayed_score

class ClusteredEvent:
    def __init__(self, primary_article: RawArticle):
        self.cluster_id = primary_article.id
        self.articles: List[RawArticle] = [primary_article]
        self.primary_title = primary_article.title
        self.matched_categories: List[str] = []
        self.bcs_score: float = 0.0
        self.importance_score: float = 2.0
        self.rank_score: float = 1.0
        self.canonical_entities: Set[str] = set()
        self.region: str = getattr(primary_article, "region", "national") or "national"
        self.match_confirmed = False  # sure enough of its published match to add sources to that story

def headline_tokens(text: str) -> set:
    return {w for w in re.findall(r"[\w\u0980-\u09FF]{3,}", (text or "").lower())}


def _stems(text: str) -> set:
    """Words cut to their first 4 characters, so Bengali inflections of one word
    (ব্যবহার / ব্যবহারে, প্রণয়ন / প্রণয়নের) count as the same word."""
    return {w[:4] for w in headline_tokens(text)}


def similar_headlines(a: str, b: str) -> bool:
    """Same-event check on two headlines in one language. Needs at least 4 stems on
    both sides; matches on Jaccard >= 0.6, or when one headline is mostly contained in
    the other (>= 0.75 of the shorter, with at least 5 shared stems)."""
    ta, tb = _stems(a), _stems(b)
    if len(ta) < 4 or len(tb) < 4:
        return False
    shared = len(ta & tb)
    return shared / len(ta | tb) >= 0.6 or (shared >= 5 and shared / min(len(ta), len(tb)) >= 0.75)


def extract_canonical_entities(text: str) -> Set[str]:
    """Extracts normalized entity slugs across English and Bengali text."""
    text_lower = text.lower()
    entities = set()
    for entity_slug, variants in CANONICAL_ENTITIES.items():
        if any(v in text_lower for v in variants):
            entities.add(entity_slug)
    return entities

def categorize_article(text: str, source_hint: str = "", category_hint: str = "") -> List[str]:
    """
    Matches text against INTEREST_CATEGORIES keywords using strict word boundaries.
    Ranks categories by keyword frequency so the highest-signal category comes first.
    Uses category_hint to guide specialized feeds.
    """
    text_lower = text.lower()
    cat_scores = {}

    # Seed baseline score from feed metadata if provided
    if category_hint and category_hint in INTEREST_CATEGORIES:
        cat_scores[category_hint] = 2

    for cat_id, meta in INTEREST_CATEGORIES.items():
        score = cat_scores.get(cat_id, 0)
        for kw in meta["keywords"]:
            kw_clean = kw.strip().lower()
            if not kw_clean:
                continue
            if re.match(r'^[a-zA-Z0-9\s]+$', kw_clean):
                pattern = r'\b' + re.escape(kw_clean) + r'\b'
            else:
                pattern = r'(?:^|[^\w\u0980-\u09FF])' + re.escape(kw_clean) + r'(?:$|[^\w\u0980-\u09FF])'
            matches = len(re.findall(pattern, text_lower))
            score += matches
        if score > 0:
            cat_scores[cat_id] = score

    if cat_scores:
        # Sort by match frequency descending so the most prominent theme is index 0
        sorted_cats = sorted(cat_scores.keys(), key=lambda c: cat_scores[c], reverse=True)
        return sorted_cats

    if category_hint and category_hint in INTEREST_CATEGORIES:
        return [category_hint]

    # Intelligent content-based fallback if no taxonomy keyword hit
    hint = source_hint.lower()
    if any(k in hint for k in ["tech", "science", "digital", "gadget", "cyber", "ai"]):
        return ["tech_innovation"]
    if any(k in hint for k in ["business", "financial", "economy", "market", "trade"]):
        return ["economy_business"]
    if any(k in hint for k in ["world", "international", "global", "foreign", "bbc", "al jazeera", "reuters", "politico", "dw"]):
        return ["world_diplomacy"]
    if any(k in hint for k in ["climate", "environment", "nature", "earth", "energy"]):
        return ["climate_environment"]
    if any(k in hint for k in ["crime", "justice", "law", "politics"]):
        return ["governance_law"]

    # Check for general international markers before blindly falling back
    intl_markers = [
        "president", "minister", "foreign", "un ", "united nations", "white house", 
        "kremlin", "embassy", "diplomat", "treaty", "nato", "sanctions", "border",
        "india", "china", "usa", "uk ", "russia", "israel", "gaza", "iran", "myanmar"
    ]
    if any(im in text_lower for im in intl_markers):
        return ["world_diplomacy"]

    # Default to governance_law only for local BD political/administrative reporting
    return ["governance_law"]

def calculate_bcs_relevance(text: str) -> float:
    """
    Computes an academic BCS relevance score (0.0 to 10.0).
    High score for Constitution, Economic data, Judiciary, Treaties, Governance reforms, and Major Cabinet/Political transitions.
    """
    score = 0.0
    text_lower = text.lower()
    
    high_yield_signals = {
        # Economic / Planning (Paper V)
        "inflation": 2.5, "মুদ্রাস্ফীতি": 2.5, "মূল্যস্ফীতি": 2.5,
        "bangladesh bank": 2.5, "বাংলাদেশ ব্যাংক": 2.5, "repo rate": 2.5, "রেপো রেট": 2.5,
        "imf": 2.0, "world bank": 2.0, "bbs": 2.0, "gdp": 2.0, "বাজেট": 2.5, "budget": 2.5,
        "tax": 1.5, "nbr": 2.0, "রাজস্ব": 2.0, "রিজার্ভ": 2.5, "forex reserve": 2.5,
        
        # Constitutional / Judicial (Paper V)
        "constitution": 3.0, "সংবিধান": 3.0, "high court": 2.5, "supreme court": 2.5,
        "হাইকোর্ট": 2.5, "সুপ্রিম কোর্ট": 2.5, "writ": 2.5, "রিট": 2.5, "bpsc": 3.0,
        "ordinance": 2.0, "অধ্যাদেশ": 2.0, "গেজেট": 2.0, "gazette": 2.0,
        "fundamental right": 2.5, "মৌলিক অধিকার": 2.5,
        
        # Governance, Cabinet & High-Impact Political Developments (Paper V)
        "resignation": 2.5, "পদত্যাগ": 2.5, "cabinet": 2.5, "মন্ত্রিসভা": 2.5,
        "interim government": 3.0, "অন্তর্বর্তী": 3.0, "উপদেষ্টা": 2.5, "adviser": 2.5,
        "ishraque": 2.5, "ইশরাক": 2.5, "bnp": 2.0, "বিএনপি": 2.0,
        "election": 2.5, "নির্বাচন": 2.5, "reform": 2.0, "সংস্কার": 2.0,
        
        # Diplomatic / International (Paper VI)
        "bilateral": 2.0, "treaty": 2.5, "united nations": 2.0, "জাতিসংঘ": 2.0,
        "দ্বিপক্ষীয়": 2.0, "পররাষ্ট্র": 2.0, "foreign policy": 2.0, "সমঝোতা স্মারক": 2.5, "mou": 2.0,
        "geopolitics": 2.0, "ভূরাজনীতি": 2.0, "rohingya": 2.0, "রোহিঙ্গা": 2.0,
        
        # Climate / Infrastructure (Paper VII / Geo)
        "delta plan": 3.0, "ব-দ্বীপ পরিকল্পনা": 3.0, "renewable energy": 2.0, "নবায়নযোগ্য জ্বালানি": 2.0,
        "biodiversity": 2.0, "জীববৈচিত্র্য": 2.0,
        
        # Science & Tech (Paper IV)
        "cybersecurity": 2.5, "সাইবার নিরাপত্তা": 2.5, "artificial intelligence": 2.5, "এআই": 2.0
    }
    
    for term, weight in high_yield_signals.items():
        if term in text_lower:
            score += weight
            
    return min(score, 10.0)

def cluster_and_tag_articles(articles: List[RawArticle]) -> List[ClusteredEvent]:
    """
    Groups related articles using event-specific cross-lingual entity co-occurrence + token overlap.
    Merges Bengali and English stories on the exact same event without runaway snowballing.
    """
    clusters: List[ClusteredEvent] = []
    # Broad thematic entities that appear in hundreds of stories and should not cluster events alone
    GENERIC_THEMATIC_ENTITIES = {"interim_cabinet", "bnp_politics", "election_commission", "anti_corruption"}
    
    for art in articles:
        combined_text = f"{art.title} {art.summary_raw or ''} {art.body_text or ''}"
        
        # 1. Relevance filter: drop foreign noise / irrelevant commercial deals
        if not is_article_relevant_to_bd(art.title, combined_text, art.source):
            continue

        art_entities = extract_canonical_entities(combined_text)
        art_tokens = set(re.findall(r"\w{4,}", art.title.lower()))
        
        matched_cluster = None
        
        for cluster in clusters:
            # Cap maximum articles per cluster to avoid runaway clusters
            if len(cluster.articles) >= 5:
                continue

            # Compare against the SEED article's entities to prevent snowballing
            seed_entities = getattr(cluster, "seed_entities", cluster.canonical_entities)
            specific_overlap = (art_entities & seed_entities) - GENERIC_THEMATIC_ENTITIES
            cluster_tokens = set(re.findall(r"\w{4,}", cluster.primary_title.lower()))
            
            # Match 1: Shares 2+ event-specific canonical entities (e.g. 'bangladesh_bank' + 'repo_rate')
            if len(specific_overlap) >= 2:
                matched_cluster = cluster
                break
                
            # Match 2: 1 event-specific entity (e.g. 'ishraque_issue', 'repo_rate', 'delta_plan') PLUS at least 1 common title token
            if len(specific_overlap) >= 1 and len(art_tokens & cluster_tokens) >= 1:
                matched_cluster = cluster
                break
            
            # Match 3: High title token overlap (same-language reporting on the exact same event)
            if len(art_tokens & cluster_tokens) >= 3:
                matched_cluster = cluster
                break
                
        if matched_cluster:
            matched_cluster.articles.append(art)
            if getattr(art, "region", "national") == "national":
                matched_cluster.region = "national"
            matched_cluster.bcs_score = max(matched_cluster.bcs_score, calculate_bcs_relevance(combined_text))
        else:
            new_cluster = ClusteredEvent(art)
            new_cluster.seed_entities = art_entities
            new_cluster.canonical_entities = art_entities
            cat_hint = getattr(art, "category_hint", None) or ""
            new_cluster.matched_categories = categorize_article(combined_text, art.source, cat_hint)
            new_cluster.bcs_score = calculate_bcs_relevance(combined_text)
            clusters.append(new_cluster)
            
    # Calculate Base Importance and Time-Decayed Rank Score for each cluster
    for cluster in clusters:
        # The rules above match topics; only reports whose headline agrees with the
        # lead's count as the same event for writing, scoring and citing.
        lead = cluster.articles[0]
        cluster.articles = [lead] + [a for a in cluster.articles[1:] if similar_headlines(lead.title, a.title)]
        cluster_text = f"{cluster.primary_title} " + " ".join(a.title for a in cluster.articles)
        cluster.importance_score = compute_base_importance(
            cluster.primary_title,
            cluster_text,
            cluster.articles[0].source,
            cluster_size=len(cluster.articles),
            matched_categories=cluster.matched_categories
        )
        cluster.rank_score = compute_time_decayed_score(
            cluster.importance_score,
            cluster.articles[0].published_at
        )

    # Sort clusters by Time-Decayed Rank Score descending (Freshness + Importance)
    clusters.sort(key=lambda c: c.rank_score, reverse=True)
    return clusters
