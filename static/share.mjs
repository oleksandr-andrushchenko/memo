// No third-party SDKs or tracking scripts. Platforms receive a URL only on click.
export function shareTargets(text, url) {
  const encodedText = encodeURIComponent(text);
  const encodedURL = encodeURIComponent(url);
  const combined = encodeURIComponent(`${text}\n${url}`);
  return [
    ["WhatsApp", `https://wa.me/?text=${combined}`, "whatsapp"],
    ["Telegram", `https://t.me/share/url?url=${encodedURL}&text=${encodedText}`, "telegram"],
    ["X", `https://twitter.com/intent/tweet?text=${encodedText}&url=${encodedURL}`, "twitter-x"],
    ["Bluesky", `https://bsky.app/intent/compose?text=${combined}`, "bluesky"],
    ["Threads", `https://www.threads.net/intent/post?text=${combined}`, "threads"],
    ["Facebook", `https://www.facebook.com/sharer/sharer.php?u=${encodedURL}`, "facebook"],
    ["LinkedIn", `https://www.linkedin.com/sharing/share-offsite/?url=${encodedURL}`, "linkedin"],
    ["Reddit", `https://www.reddit.com/submit?url=${encodedURL}&title=${encodedText}`, "reddit"],
    ["Email", `mailto:?subject=${encodedText}&body=${combined}`, "envelope"],
  ].filter(([, href]) => href);
}

export function itemURL(baseURL, id) {
  const url = new URL(baseURL);
  url.hash = id ? `item-${id}` : "";
  return url.href;
}

export function sharingText(item, action = "item", site = {}) {
  const name = site.project_name || "Memo";
  if (!item) {
    const parts = [site.title, `Help shape the ${name}`, site.tagline].filter(Boolean);
    return parts.map((part, i) => i === parts.length - 1 || /[.!?…]$/.test(part) ? part : `${part}.`).join(" ");
  }
  const prefix = action === "vote" ? "I support" : action === "created" ? "I proposed" : "A principle worth discussing";
  return `${prefix}: “${item.title}” — help shape the ${name}`;
}
