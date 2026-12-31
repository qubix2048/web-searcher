
import ipaddress
import json
import re
import socket
import subprocess
from urllib.parse import urlparse, urljoin

import bleach
from bs4 import BeautifulSoup
from flask import Flask, jsonify, request, send_from_directory


app = Flask(__name__)

MAX_CONTENT_SIZE = 2 * 1024 * 1024
REQUEST_TIMEOUT = 15

SEARCH_URL = "https://html.duckduckgo.com/html/"


# --------------------------------------------------
# URL VALIDATION
# --------------------------------------------------

def validate_url(url):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("A URL is required.")

    url = url.strip()

    if len(url) > 2048:
        raise ValueError("URL is too long.")

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only HTTP and HTTPS URLs are supported.")

    if not parsed.hostname:
        raise ValueError("Invalid URL.")

    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are not supported.")

    hostname = parsed.hostname.lower()

    if hostname in ("localhost", "localhost.localdomain"):
        raise ValueError("Local addresses are not allowed.")

    try:
        addresses = socket.getaddrinfo(
            hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM
        )
    except socket.gaierror:
        raise ValueError("Could not resolve the website address.")

    if not addresses:
        raise ValueError("Website address could not be resolved.")

    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])

        if not ip.is_global:
            raise ValueError("Private or restricted addresses are not allowed.")

    return url


# --------------------------------------------------
# CURL FETCHING
# --------------------------------------------------

def curl_fetch(url, post_data=None):

    command = [
        "curl",
        "--silent",
        "--show-error",
        "--fail",
        "--location",
        "--max-redirs", "0",
        "--max-time", str(REQUEST_TIMEOUT),
        "--max-filesize", str(MAX_CONTENT_SIZE),
        "--proto", "=http,https",
        "--user-agent", "WebSearch/1.0"
    ]

    if post_data is not None:
        command.extend([
            "--data-urlencode",
            "q=" + post_data
        ])

    command.append(url)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=REQUEST_TIMEOUT + 3,
            check=False
        )

    except FileNotFoundError:
        raise RuntimeError("curl is not installed or is not in PATH.")

    except subprocess.TimeoutExpired:
        raise RuntimeError("The website took too long to respond.")

    if result.returncode != 0:
        raise RuntimeError("Could not retrieve website contents.")

    if len(result.stdout) > MAX_CONTENT_SIZE:
        raise RuntimeError("Website content is too large.")

    return result.stdout.decode("utf-8", errors="replace")


# --------------------------------------------------
# HTML SANITIZATION
# --------------------------------------------------

ALLOWED_TAGS = bleach.sanitizer.ALLOWED_TAGS.union({
    "html",
    "head",
    "body",
    "title",
    "meta",
    "main",
    "header",
    "footer",
    "nav",
    "section",
    "article",
    "aside",
    "div",
    "span",
    "p",
    "br",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "strong",
    "em",
    "b",
    "i",
    "u",
    "s",
    "small",
    "sub",
    "sup",
    "blockquote",
    "pre",
    "code",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "td",
    "th",
    "caption",
    "img",
    "a",
    "figure",
    "figcaption",
    "picture",
    "source"
})

ALLOWED_ATTRIBUTES = {
    "*": ["class", "id", "title", "lang", "dir"],
    "a": ["href", "title"],
    "img": ["src", "alt", "width", "height"],
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan", "scope"],
    "meta": ["name", "content"],
    "ol": ["start"],
    "li": ["value"]
}


def sanitize_html(html, base_url):

    soup = BeautifulSoup(html, "html.parser")

    # Remove active and embedded content.
    for tag in soup.find_all([
        "script",
        "style",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "applet",
        "form",
        "input",
        "button",
        "textarea",
        "select",
        "link",
        "base"
    ]):
        tag.decompose()

    # Resolve relative links and image URLs.
    for tag in soup.find_all(["a", "img", "source"]):

        attribute = "href" if tag.name == "a" else "src"

        if tag.has_attr(attribute):
            tag[attribute] = urljoin(base_url, tag[attribute])

    clean_html = bleach.clean(
        str(soup),
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        protocols={"http", "https", "mailto"},
        strip=True
    )

    return clean_html


# --------------------------------------------------
# SEARCH
# --------------------------------------------------

def search_web(query):

    if not isinstance(query, str) or not query.strip():
        raise ValueError("Enter a search query.")

    if len(query) > 300:
        raise ValueError("Search query is too long.")

    raw_html = curl_fetch(
        SEARCH_URL,
        post_data=query.strip()
    )

    soup = BeautifulSoup(raw_html, "html.parser")

    results = []

    for result in soup.select(".result"):

        link = result.select_one(".result__a")
        description = result.select_one(".result__snippet")

        if not link:
            continue

        title = link.get_text(" ", strip=True)
        href = link.get("href", "")

        if not href:
            continue

        parsed = urlparse(href)

        # DuckDuckGo may provide redirect URLs.
        if "duckduckgo.com" in (parsed.hostname or ""):
            from urllib.parse import parse_qs

            destination = parse_qs(parsed.query).get("uddg", [])

            if destination:
                href = destination[0]

        try:
            href = validate_url(href)
        except ValueError:
            continue

        results.append({
            "title": title,
            "url": href,
            "description": (
                description.get_text(" ", strip=True)
                if description else ""
            )
        })

        if len(results) >= 15:
            break

    return results


# --------------------------------------------------
# FLASK ROUTES
# --------------------------------------------------

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/api/search", methods=["POST"])
def api_search():

    try:
        data = request.get_json(silent=True) or {}

        query = data.get("query", "")

        results = search_web(query)

        return jsonify({
            "success": True,
            "results": results
        })

    except (ValueError, RuntimeError) as error:
        return jsonify({
            "error": str(error)
        }), 400

    except Exception:
        app.logger.exception("Search failed")

        return jsonify({
            "error": "An unexpected search error occurred."
        }), 500


@app.route("/api/fetch", methods=["POST"])
def api_fetch():

    try:
        data = request.get_json(silent=True) or {}

        url = validate_url(data.get("url", ""))

        raw_html = curl_fetch(url)

        soup = BeautifulSoup(raw_html, "html.parser")

        title_tag = soup.find("title")

        title = (
            title_tag.get_text(" ", strip=True)
            if title_tag else url
        )

        clean_html = sanitize_html(raw_html, url)

        return jsonify({
            "success": True,
            "title": title[:200],
            "url": url,
            "html": clean_html
        })

    except (ValueError, RuntimeError) as error:
        return jsonify({
            "error": str(error)
        }), 400

    except Exception:
        app.logger.exception("Website fetch failed")

        return jsonify({
            "error": "An unexpected website loading error occurred."
        }), 500


# --------------------------------------------------
# START SERVER
# --------------------------------------------------

if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )
