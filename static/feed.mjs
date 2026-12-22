// Keep the complete loaded prefix fresh, rather than combining stale ranking pages.
export class LiveFeed {
  constructor(fetchSnapshot, pageSize = 10) {
    this.fetchSnapshot = fetchSnapshot;
    this.pageSize = pageSize;
    this.serial = 0;
    this.select("human", "top");
  }

  select(ranking, view, authorKind = "all", search = "") {
    this.serial += 1;
    this.ranking = ranking;
    this.view = view;
    this.authorKind = authorKind;
    this.search = search;
    this.limit = this.pageSize;
    this.snapshot = null;
    this.pending = false;
    this.loadingMore = false;
    this.loadError = null;
  }

  hydrate(snapshot) {
    if (!snapshot || snapshot.view !== this.view || snapshot.ranking !== this.ranking
        || (snapshot.author_kind ?? "all") !== this.authorKind
        || snapshot.offset !== 0 || snapshot.limit !== this.pageSize
        || !Array.isArray(snapshot.items) || snapshot.items.length > this.pageSize) return false;
    this.snapshot = snapshot;
    this.limit = this.pageSize;
    return true;
  }

  async refresh(more = false) {
    const request = ++this.serial;
    const { ranking, view, limit, authorKind } = this;
    this.pending = true;
    try {
      // Append only the next ranked page on scroll. Polls still rebuild the live window.
      const append = more && this.snapshot?.next_cursor;
      const snapshots = append ? [this.snapshot] : [];
      for (let offset = append ? this.snapshot.items.length : 0; offset < limit; offset += 1000) {
        const size = Math.min(1000, limit - offset);
        const cursor = snapshots.at(-1)?.next_cursor;
        const page = await this.fetchSnapshot({ ranking, view, author_kind: authorKind,
          ...(this.search && { q: this.search }), ...(cursor ? { cursor } : { offset }), limit: size });
        if (request !== this.serial) return null;
        if (page.ranking !== ranking || (page.author_kind ?? "all") !== authorKind || page.limit !== size) {
          throw new Error("The API needs updating. Restart the application and reload this page");
        }
        snapshots.push(page);
        if (!page.has_more) break;
      }
      const unique = new Map();
      for (const page of snapshots) for (const item of page.items) if (!unique.has(item.id)) unique.set(item.id, item);
      const items = [...unique.values()];
      const score = ranking === "all" ? "total_votes" : `${ranking}_votes`;
      // Common ground uses the server's cross-group percentages, not raw votes.
      if (view !== "common") items.sort((a, b) => view === "newest"
        ? b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id)
        : b[score] - a[score] || a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
      const latest = snapshots.at(-1);
      this.snapshot = { ...latest, offset: 0, limit, items, has_more: latest.has_more };
      this.loadingMore = false;
      this.pending = false;
      return this.snapshot;
    } catch (error) {
      if (request !== this.serial) return null;
      this.pending = false;
      if (this.loadingMore) {
        this.limit = Math.max(this.pageSize, Math.ceil(this.snapshot.items.length / this.pageSize) * this.pageSize);
        this.loadingMore = false;
        this.loadError = error;
      }
      throw error;
    }
  }

  async loadMore() {
    if (this.pending || !this.snapshot?.has_more) return null;
    this.limit += this.pageSize;
    this.loadingMore = true;
    this.loadError = null;
    return this.refresh(true);
  }
}
