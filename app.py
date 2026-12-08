"""
Grocery Receipt Tracker — Streamlit dashboard
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path
from datetime import datetime

import streamlit as st
import plotly.express as px
import plotly.graph_objects as go

import datastore
import aggregate
import aldi_parser_shim as aldi_parser
import kroger_parser_shim as kroger_parser

st.set_page_config(
    page_title="Grocery Tracker",
    page_icon="🛒",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Theme — dark tactical / ops-dashboard aesthetic
# ---------------------------------------------------------------------------
THEME_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@300;400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap');

html, body, [class*="css"] {
  font-family: 'IBM Plex Sans', -apple-system, BlinkMacSystemFont, sans-serif;
}

.stApp {
  background: linear-gradient(160deg, #0a0e14 0%, #0d1219 40%, #0a1018 100%);
  color: #e8edf2;
}

/* Sidebar */
section[data-testid="stSidebar"] {
  background: #080c12 !important;
  border-right: 1px solid #1a2332;
}
section[data-testid="stSidebar"] * {
  color: #c8d0da !important;
}
section[data-testid="stSidebar"] .stRadio label {
  color: #c8d0da !important;
}

/* Headings */
h1, h2, h3 {
  font-family: 'IBM Plex Sans', sans-serif !important;
  font-weight: 600 !important;
  letter-spacing: -0.02em;
  color: #f0f4f8 !important;
}
h1 {
  font-size: 1.85rem !important;
  border-bottom: 1px solid #1e2a3a;
  padding-bottom: 0.4rem;
}

/* Metric cards */
div[data-testid="stMetric"] {
  background: linear-gradient(145deg, #111820 0%, #0e141c 100%);
  border: 1px solid #1e2a3a;
  border-radius: 6px;
  padding: 0.85rem 1rem;
  box-shadow: 0 0 0 1px rgba(0, 180, 255, 0.04);
}
div[data-testid="stMetric"] label {
  color: #7a8a9a !important;
  font-size: 0.75rem !important;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  font-weight: 500 !important;
}
div[data-testid="stMetric"] [data-testid="stMetricValue"] {
  color: #00c8ff !important;
  font-family: 'IBM Plex Mono', monospace !important;
  font-weight: 500 !important;
  font-size: 1.45rem !important;
}
div[data-testid="stMetric"] [data-testid="stMetricDelta"] {
  font-size: 0.8rem !important;
}

/* Big month banner */
.month-banner {
  font-family: 'IBM Plex Sans', sans-serif;
  font-size: 2.4rem;
  font-weight: 700;
  letter-spacing: -0.03em;
  color: #f0f4f8;
  margin: 0.2rem 0 0.6rem 0;
  line-height: 1.1;
}
.month-banner span {
  color: #00c8ff;
  font-weight: 600;
}

/* Section labels */
.section-label {
  font-size: 0.7rem;
  text-transform: uppercase;
  letter-spacing: 0.12em;
  color: #5a6a7a;
  font-weight: 600;
  margin-bottom: 0.35rem;
}

/* Rank rows */
.rank-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.4rem 0.6rem;
  border-bottom: 1px solid #1a2332;
  font-size: 0.9rem;
}
.rank-num {
  font-family: 'IBM Plex Mono', monospace;
  color: #00c8ff;
  font-weight: 600;
  min-width: 1.6rem;
}
.rank-up { color: #3dd68c; font-weight: 600; }
.rank-down { color: #ff6b6b; font-weight: 600; }
.rank-new { color: #f0c040; font-weight: 600; }

/* Buttons */
.stButton > button {
  border-radius: 4px !important;
  border: 1px solid #1e3a5f !important;
  background: #0f1a28 !important;
  color: #c8d8e8 !important;
}
.stButton > button:hover {
  border-color: #00c8ff !important;
  color: #00c8ff !important;
}
.stButton > button[kind="primary"] {
  background: linear-gradient(135deg, #0a3a55 0%, #0d4a6a 100%) !important;
  border-color: #00a0d0 !important;
  color: #e8f4ff !important;
}

/* Radio / select */
div[role="radiogroup"] label {
  color: #c8d0da !important;
}

/* Expander */
.streamlit-expanderHeader {
  background: #0e141c !important;
  border: 1px solid #1a2332 !important;
  border-radius: 4px !important;
  color: #c8d0da !important;
}

/* Dataframes */
div[data-testid="stDataFrame"] {
  border: 1px solid #1a2332;
  border-radius: 4px;
}

/* Divider */
hr {
  border-color: #1a2332 !important;
}

/* Caption */
.stCaption, small {
  color: #6a7a8a !important;
}

/* Hide Streamlit chrome clutter a bit */
#MainMenu {visibility: hidden;}
footer {visibility: hidden;}
</style>
"""

st.markdown(THEME_CSS, unsafe_allow_html=True)

# Plotly shared dark layout
PLOTLY_LAYOUT = dict(
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor="rgba(0,0,0,0)",
    font=dict(family="IBM Plex Sans, sans-serif", color="#c8d0da", size=12),
    margin=dict(t=48, b=40, l=48, r=24),
    dragmode=False,
)
CHART_CONFIG = {"staticPlot": True, "displayModeBar": False}

# Bar colors (cool cyan/blue) vs pie colors (fixed per store)
BAR_COLOR = "#00a8e8"
BAR_COLOR_ALT = "#0077aa"
STORE_PIE_COLORS = {
    "aldi": "#f0a030",    # amber
    "kroger": "#3d8fd1",  # steel blue
}
PIE_FALLBACK = ["#e07040", "#c05060", "#8060a0", "#30a090"]


def _store_color(store: str) -> str:
    return STORE_PIE_COLORS.get((store or "").lower(), "#888888")


def _pie_colors_for(by_store: dict) -> list[str]:
    colors = []
    fallback_i = 0
    for s in by_store.keys():
        key = (s or "").lower()
        if key in STORE_PIE_COLORS:
            colors.append(STORE_PIE_COLORS[key])
        else:
            colors.append(PIE_FALLBACK[fallback_i % len(PIE_FALLBACK)])
            fallback_i += 1
    return colors
