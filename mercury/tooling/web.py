"""Narrow, career-oriented web integrations. No arbitrary browser code or external submission."""

from html.parser import HTMLParser
from urllib.parse import urlsplit
from ipaddress import ip_address
from threading import Thread, Lock, Event
from time import monotonic
import httpx
from mercury.execution.runtime import HarnessError, uid, now, digest
from mercury.governance.policy import record, safe_url
from mercury.verification.checks import verify_snapshot


def public_job_url(url, hosts):
    url = safe_url(url)
    p = urlsplit(url)
    try:
        port = p.port
    except ValueError:
        raise HarnessError("Invalid URL port.")
    host = (p.hostname or "").lower()
    try:
        ip_address(host)
        raise HarnessError("IP-address destinations are not supported.")
    except ValueError:
        pass
    if (
        p.scheme != "https"
        or port not in (None, 443)
        or host not in hosts
        or host == "localhost"
        or host.endswith((".local", ".internal", ".localhost"))
    ):
        raise HarnessError(
            "Destination must be an explicitly configured HTTPS recruitment host.", 403
        )
    return url


class PlainPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.text = []
        self.title = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden += 1
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self.hidden = max(0, self.hidden - 1)
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.hidden:
            return
        t = " ".join(data.split())
        if t:
            self.text.append(t)
        if self.in_title and t:
            self.title.append(t)


LABELS = {
    "first_name": ("First name", "Given name"),
    "last_name": ("Last name", "Family name", "Surname"),
    "full_name": ("Full name", "Name"),
    "email": ("Email", "Email address"),
    "phone": ("Phone", "Phone number", "Telephone"),
    "linkedin": ("LinkedIn", "LinkedIn profile", "LinkedIn URL"),
    "portfolio": ("Portfolio", "Portfolio URL", "Website"),
}


class BrowserPreview:
    """Visible, isolated browser preview: static form only, no writes, no submit or uploads."""

    def __init__(self, settings):
        self.settings = settings
        self.lock = Lock()

    def fill(self, url, fields):
        if not self.settings.browser_enabled:
            raise HarnessError(
                "Browser preview is disabled. Enable it explicitly in server settings.", 403
            )
        public_job_url(url, self.settings.web_hosts)
        if not self.lock.acquire(blocking=False):
            raise HarnessError("A browser preview is already open.", 409)
        ready = Event()
        output = {}
        cancelled = Event()

        def worker():
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as p:
                    browser = p.chromium.launch(channel="msedge", headless=False)
                    try:
                        context = browser.new_context(
                            java_script_enabled=False,
                            accept_downloads=False,
                            service_workers="block",
                        )
                        page = context.new_page()

                        def guard(route):
                            try:
                                public_job_url(route.request.url, self.settings.web_hosts)
                            except HarnessError:
                                route.abort()
                                return
                            if route.request.method not in ("GET", "HEAD"):
                                route.abort()
                                return
                            route.continue_()

                        context.route("**/*", guard)
                        page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        if page.url != url:
                            raise HarnessError(
                                "Unexpected page navigation; fill was not attempted.", 409
                            )
                        # Once the page is shown, block all outgoing network requests before entering values.
                        context.set_offline(True)
                        if cancelled.is_set():
                            return
                        filled = []
                        unresolved = []
                        for key, value in fields.items():
                            if not value:
                                continue
                            found = False
                            for label in LABELS[key]:
                                loc = page.get_by_label(label, exact=True)
                                if loc.count() != 1:
                                    continue
                                try:
                                    if (
                                        loc.evaluate(
                                            '(e) => e.tagName === "INPUT" && ["text","email","tel","url"].includes(e.type) && !e.readOnly && !e.disabled'
                                        )
                                        and loc.is_visible()
                                    ):
                                        loc.fill(value, timeout=1500)
                                        found = True
                                        break
                                except Exception:
                                    continue
                            (filled if found else unresolved).append(key)
                        output.update(
                            {
                                "filled": filled,
                                "unresolved": unresolved,
                                "externalSubmitted": False,
                                "mode": "offline review preview",
                            }
                        )
                        ready.set()
                        end = monotonic() + 180
                        while not page.is_closed() and monotonic() < end and not cancelled.is_set():
                            page.wait_for_timeout(1000)
                    finally:
                        browser.close()
            except Exception as exc:
                output["error"] = type(exc).__name__
                ready.set()
            finally:
                self.lock.release()

        Thread(target=worker, daemon=True).start()
        if not ready.wait(25):
            cancelled.set()
            raise HarnessError("Browser preview timed out.", 504)
        if "error" in output:
            raise HarnessError("Browser preview unavailable: " + output["error"], 502)
        return output


class WebTools:
    def __init__(self, store, settings, browser=None):
        self.store = store
        self.settings = settings
        self.browser = browser or BrowserPreview(settings)

    def search(self, user_id, b):
        if self.settings.web_search_provider == "openai":
            from mercury.tooling.openai_search import search_public

            return search_public(self.settings, b.query, b.limit)
        if self.settings.web_search_provider != "brave":
            raise HarnessError("Unknown web search provider.", 503)
        if not self.settings.web_search_key:
            raise HarnessError("Configure MERCURY_WEB_SEARCH_KEY to enable live search.", 503)
        try:
            with httpx.Client(timeout=12, follow_redirects=False, trust_env=False) as c:
                r = c.get(
                    self.settings.web_search_url,
                    params={"q": b.query, "count": b.limit},
                    headers={
                        "X-Subscription-Token": self.settings.web_search_key,
                        "Accept": "application/json",
                    },
                )
                r.raise_for_status()
                raw = r.json().get("web", {}).get("results", [])
            results = []
            for x in raw[: b.limit]:
                try:
                    url = safe_url(x["url"])
                except (KeyError, HarnessError):
                    continue
                if url:
                    results.append(
                        {
                            "title": str(x.get("title", ""))[:300],
                            "url": url,
                            "snippet": str(x.get("description", ""))[:1200],
                        }
                    )
            return {
                "query": b.query,
                "results": results,
                "provider": "Brave-compatible search",
                "retrievedAt": now(),
                "untrusted": True,
            }
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise HarnessError("Web search provider failed.", 502)

    def read(self, user_id, b):
        url = public_job_url(b.url, self.settings.web_hosts)
        try:
            with httpx.Client(timeout=12, follow_redirects=False, trust_env=False) as c:
                with c.stream("GET", url, headers={"Accept": "text/html,text/plain"}) as r:
                    r.raise_for_status()
                    ctype = r.headers.get("content-type", "").lower()
                    if not ("text/html" in ctype or "text/plain" in ctype):
                        raise HarnessError("Only HTML and plain text are supported.")
                    body = bytearray()
                    for chunk in r.iter_bytes():
                        body.extend(chunk)
                        if len(body) > 1000000:
                            raise HarnessError("Page exceeds read budget.", 413)
                    raw = body.decode(r.encoding or "utf-8", errors="replace")
            parser = PlainPage()
            parser.feed(raw)
            return {
                "url": url,
                "title": " ".join(parser.title)[:300],
                "text": (" ".join(parser.text) if "html" in ctype else raw)[:16000],
                "retrievedAt": now(),
                "untrusted": True,
            }
        except httpx.HTTPError:
            raise HarnessError(
                "Could not read approved recruitment page; redirects are not followed.", 502
            )

    def prepare(self, user_id, b):
        s = self.store.read(user_id)
        a = record(s, "applications", b.applicationId)
        verify_snapshot(s, a)
        job = record(s, "jobs", a["jobId"])
        url = public_job_url(job["url"], self.settings.web_hosts)
        if a["status"] != "Draft":
            raise HarnessError("Only draft applications can be prepared.")
        fields = {k: v for k, v in b.fields.model_dump().items() if v}
        draft = {
            "id": uid(),
            "applicationId": a["id"],
            "jobId": job["id"],
            "resumeId": a["resumeId"],
            "url": url,
            "fields": fields,
            "resumeHash": digest(a["resumeSnapshot"]["content"]),
            "createdAt": now(),
            "externalSubmitted": False,
        }
        return self.store.mutate(
            user_id, lambda state: (state["formDrafts"].append(draft), draft)[1]
        )

    def fill(self, user_id, b):
        s = self.store.read(user_id)
        draft = record(s, "formDrafts", b.draftId)
        a = record(s, "applications", draft["applicationId"])
        verify_snapshot(s, a)
        job = record(s, "jobs", a["jobId"])
        if (
            a["status"] != "Draft"
            or draft["jobId"] != a["jobId"]
            or draft["resumeId"] != a["resumeId"]
            or draft["resumeHash"] != digest(a["resumeSnapshot"]["content"])
            or draft["url"] != job["url"]
        ):
            raise HarnessError("Draft provenance changed.", 409)
        if not draft["fields"]:
            raise HarnessError(
                "Add contact fields to a new form draft before opening a browser preview."
            )
        result = self.browser.fill(
            public_job_url(draft["url"], self.settings.web_hosts), draft["fields"]
        )
        return {"draftId": draft["id"], "url": draft["url"], **result, "externalSubmitted": False}
