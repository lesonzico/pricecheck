import os
import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

CATEGORY_URL = "https://www.dienmayxanh.com/tu-lanh-lg"
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MONEY_VALUE = re.compile(r"\d[\d.]*")
BLOCK_MARKERS = re.compile(
    r"captcha|robot check|verify you are human|access denied|too many requests|"
    r"xác minh bạn không phải|xác nhận bạn không phải|truy cập bị từ chối",
    re.I,
)

@dataclass
class Product:
    model: str
    current: str
    original: str

class AccessBlocked(Exception):
    pass

def blocked_page(page):
    body = page.locator("body").inner_text(timeout=5000)
    return bool(BLOCK_MARKERS.search(body) or BLOCK_MARKERS.search(page.title()))

def scrape_products():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(locale="vi-VN")
        try:
            response = page.goto(CATEGORY_URL, wait_until="domcontentloaded", timeout=60000)
            if response and response.status in (403, 429):
                raise AccessBlocked(f"Trang trả về HTTP {response.status}.")
            try:
                page.get_by_text("Tủ lạnh LG", exact=False).first.wait_for(timeout=20000)
            except PlaywrightTimeoutError:
                if blocked_page(page):
                    raise AccessBlocked("Trang yêu cầu xác minh hoặc đang chặn truy cập.")
                raise RuntimeError("Không thấy danh mục tủ lạnh LG trên trang.")
            if blocked_page(page):
                raise AccessBlocked("Trang yêu cầu xác minh hoặc đang chặn truy cập.")

            # Load more only through the site's visible control.
            for _ in range(5):
                more = page.get_by_role("button", name=re.compile(r"Xem thêm.*Tủ lạnh", re.I))
                if more.count() == 0:
                    break
                more.first.click(timeout=10000)
                try:
                    page.wait_for_load_state("networkidle", timeout=5000)
                except PlaywrightTimeoutError:
                    pass
                page.wait_for_timeout(800)
                if blocked_page(page):
                    raise AccessBlocked("Trang yêu cầu xác minh hoặc đang chặn truy cập.")
            else:
                raise RuntimeError("Danh sách vẫn yêu cầu tải thêm sau 5 lần; dừng để tránh gửi dữ liệu thiếu.")

            rows = page.eval_on_selector_all(
                'a[href*="/tu-lanh/"]',
                """anchors => {
                  const money = /^\s*\d[\d.]*\s*[đ₫](?:\s*-\s*\d+\s*%)?\s*$/i;
                  const results = [];
                  for (const link of anchors) {
                    const title = (link.innerText || link.textContent || '').replace(/\s+/g, ' ').trim();
                    if (!/^LG\b/i.test(title) || !/\d+\s*lít/i.test(title)) continue;
                    let node = link;
                    for (let depth = 0; node && depth < 9; depth++, node = node.parentElement) {
                      const prices = Array.from(node.querySelectorAll('a'))
                        .filter(a => a.href === link.href)
                        .map(a => (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim())
                        .filter(text => money.test(text));
                      if (prices.length) {
                        results.push({ title, prices });
                        break;
                      }
                    }
                  }
                  return results;
                }""",
            )
            if not rows:
                if blocked_page(page):
                    raise AccessBlocked("Trang yêu cầu xác minh hoặc đang chặn truy cập.")
                raise RuntimeError("Không trích xuất được thẻ sản phẩm và giá từ trang.")

            products = {}
            for row in rows:
                values = [int(MONEY_VALUE.search(text).group().replace(".", "")) for text in row["prices"]]
                if not values:
                    continue
                model = row["title"].split()[-1].strip()
                products[model] = Product(
                    model=model,
                    current=f"{values[0]:,}".replace(",", "."),
                    original=f"{values[1]:,}".replace(",", ".") if len(values) > 1 else "không hiển thị",
                )

            count_match = re.search(r"(\d+)\s*Tủ lạnh LG", page.locator("body").inner_text(), re.I)
            expected = int(count_match.group(1)) if count_match else None
            if expected and len(products) < expected:
                raise RuntimeError(f"Trang báo {expected} sản phẩm nhưng chỉ đọc được {len(products)}; không gửi bảng thiếu.")
            return sorted(products.values(), key=lambda item: item.model.casefold())
        finally:
            browser.close()

def send_telegram(text, token, chat_id):
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text},
        timeout=30,
    )
    if not response.ok or not response.json().get("ok"):
        raise RuntimeError("Telegram không xác nhận gửi tin nhắn.")

def main():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_CHAT_ID trong GitHub Secrets.")
    try:
        products = scrape_products()
        now = datetime.now(LOCAL_TZ).strftime("%d/%m/%Y %H:%M")
        lines = [
            f"Tủ lạnh LG Điện Máy Xanh — cập nhật {now} (giờ Việt Nam)",
            f"Đọc được {len(products)} mẫu. Giá gốc là giá gạch ngang nếu trang hiển thị.",
            "Model | Giá hiện tại | Giá gốc",
        ]
        lines.extend(
            f"{p.model} | {p.current}đ | {p.original}đ"
            if p.original != "không hiển thị"
            else f"{p.model} | {p.current}đ | không hiển thị"
            for p in products
        )
        send_telegram("\n".join(lines), token, chat_id)
    except AccessBlocked:
        send_telegram(
            "Không thể đọc giá tủ lạnh LG: Điện Máy Xanh trả về CAPTCHA hoặc chặn truy cập. Đã dừng, không thử vượt kiểm soát.",
            token,
            chat_id,
        )
        raise SystemExit(1)
    except Exception as exc:
        send_telegram(
            f"Không lấy được bảng giá tủ lạnh LG. Tác vụ đã dừng an toàn ({type(exc).__name__}); kiểm tra GitHub Actions logs.",
            token,
            chat_id,
        )
        raise SystemExit(1)

if __name__ == "__main__":
    main()
