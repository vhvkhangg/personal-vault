# Glossary (Vietnamese ↔ English)

Code, comments and docs use the English term. Add a row when a new domain term appears.

| Tiếng Việt | English (code) | Meaning |
|:---|:---|:---|
| Mục dữ liệu | Entry | A main record (story, film, account…) sharing id, tags, NSFW mark, trash |
| NSFW | `Entry.nsfw` | The only mark that hides an entry; seen only after the PIN |
| Đã mở khóa | Privacy mode (`PrivacyMode`) | PUBLIC: normal, without NSFW; PRIVATE: the PIN was entered |
| Thùng rác | Trash | Soft-deleted entries that can be restored |
| Kiểm trùng | Dedup check | Checking whether a name or id already exists |
| Bí danh | Alias | An extra name of an entry; stored as a name |
| Tên đã chuẩn hóa | Normalized name | NFC, case-folded, punctuation removed |
| Truyện | Fiction (`fiction.Fiction`) | Novel, comic, manhua, manhwa, webtoon… |
| Phim | Film (`film.Film`) | Movie, series, anime… |
| Tác phẩm | Work | Shared base contract of Fiction and Film |
| Xuất dữ liệu | Export (`portability`) | A markdown file per module, for an AI chat or a readable copy |
| Tiến độ | Progress | The chapter of a story the owner is at ("Chương 15.5", "Quyển 3, chương 2") |
| Chương / Ngoại truyện | Chapter / side story (`fiction.Chapter`) | What the owner keeps about one chapter: name, mark, note, summary; never its text |
| Quyển | Volume | Only for stories whose chapters count from 1 again in each |
| Đánh dấu “Có đoạn hay” | Mark | Something good happens in this chapter or episode |
| Giai đoạn | Stage (`vault.WorkArc`) | A named event or stretch of a story or film |
| Lần đọc | Run (`vault.WorkRun`) | One reading of a story, with its own dates, result and note |
| Trạng thái phát hành | Release status | Ongoing, completed… |
| Người | Person | A real person, creator or the owner ("me") |
| Tài khoản | Account | A social-media account on a platform |
| Nền tảng | Platform | Douyin, TikTok, YouTube… |
| Sổ follow | Follow log | History of follow decisions for accounts |
| Quyết định follow | Follow decision | Followed / Not following / Considering / Unfollowed |
| Quan hệ với tôi | Relationship (`people.PersonRelationship`) | What a person is to the owner, one or several; "Người lạ" (stranger) when none |
| Người tham gia | Credit (`people.Credit`) | A person's part in a work: author, artist, director, screenwriter, actor |
| Chuyển thể từ | Adapted from (`Film.adapted_from`) | The story a film was made from (what the owner calls live action) |
| Loại người | Person role (`PersonRole`) | Người sáng tác, Người của công chúng, Người quen, Chính tôi |
| Chính tôi | Me (`PersonRole.ME`) | The owner as a Person |
| Ví | Wallet | A finance account holding one currency |
| Khoản lặp lại | Repeat (`Recurring`) | What comes back every week, month or year; the app reminds, the owner enters it |
| Lần đến hạn | Turn (`RecurringTurn`) | One due day of a repeat: waiting, entered or skipped |
| Thư ngân hàng | Bank mail (`BankMail`) | What the app read of one e-mail of MB or MoMo; it waits, is entered as a transaction, or skipped |
| Ngân sách | Budget | An amount for one Chi category in one currency, from a month on or for one month only |
| Kỳ (của báo cáo) | Report period | A calendar week, a month, several months or a year |
| Lần đối chiếu | Wallet check | The balance a wallet really had on a date, compared with the app's |
| Giao dịch | Ledger entry | One income (Thu), expense (Chi) or transfer (Chuyển tiền) in a wallet |
| Danh mục | Category | Finance category |
| Tỷ giá | Exchange rate | Shown on a cross-currency transfer, derived from its two amounts |
| Nguồn tin | Feed source (`feed.Source`) | An RSS/Atom source |
| Bài mới | Feed item (`feed.Item`) | An article fetched from a source; local to each machine |
| Bài đã lưu | Saved article (`feed.Article`) | An article the owner kept; an entry that syncs |
| Địa điểm | Place (`location.Place`) | A place with address and coordinates |
| Tỉnh/thành | Province (`location.Province`) | A province-level unit of the official list |
| Phường/xã | Ward (`location.Ward`) | A commune-level unit (phường, xã, đặc khu) of the official list |
| Ghi chú | Note (`knowledge`) | A tagged markdown note |
| Vault Obsidian | Source (`reader`) | A configured Obsidian vault folder the app reads, never writes (Ideaverse) |
| Trang | Page (`reader.Page`) | A `.md` file of a vault, in the index; not a Ghi chú |
| Liên kết hỏng | Broken link | A vault link to a missing page or heading |
| Bộ sưu tập | Collection | Ordered list of mixed entries |
| Ảnh | Media (`media.Media`) | A picture attached to an entry, sealed in `PV-Media/` |
| Ảnh chính | Primary image (`is_primary`) | The entry's poster, avatar or cover; one per entry |
| Ảnh nhỏ | Small picture | The 480 px WebP copy shown in lists |
| Nhật ký | Journal entry | A dated journal post; several per day allowed |
| Gói thay đổi | Change bundle | Encrypted file of changes used for sync |
| Hộp thư đi | Outbox | Changes waiting to be bundled and pushed |
| Xung đột | Conflict | A change that cannot be applied automatically |
| Bản sao lưu | Backup | Encrypted daily copy of the database |
| Khôi phục (sao lưu) | Restore (backup) | Recreating the database from a backup |
| Khôi phục (thùng rác) | Restore (trash) | Taking an entry back out of the trash (`restore_entry`) |
| Xóa vĩnh viễn | Purge | Deleting an entry for good, only from the trash (`purge_entry`) |
| Dọn thùng rác | Empty trash | Purging every trashed entry the mode can see |
| Nhóm tag | Tag group | A family of tags (Kết thúc, Cặp đôi…); may be single choice |
| Chỉ chọn một | Single choice | A group whose tags exclude each other on one entry (HE or BE) |
| Dữ liệu tham chiếu | Reference data | Countries, languages, currencies (ISO lists) |
| Thường dùng | Common | A reference row shown first in pickers |
| Tìm kiếm chung | Global search | Search over every module, grouped by module |
| Tìm trong module | Module search | Search within one module, paged |
| Tìm trong vault | Reader search | Search over vault pages by words and meaning, opening the best heading |
| Trợ lý | Assistant (`assistant`) | The chunk index, Reader search and (later) RAG answers |
| Đoạn | Chunk (`assistant.Chunk`) | A piece of a page under one heading, with words and vector |
| Vector | Embedding | Numbers Ollama computes for a chunk's meaning |
| Chuỗi đánh dấu | Canary (`CANARY-PRIVATE`) | Marker in NSFW test data to detect leaks |
| Lát cắt | Slice | A small feature done end to end, spec to commit |
| Trích dẫn | Citation | A link from a RAG answer to its source heading |
| Chưa canon | Non-canon | Ideaverse notes from `IDEAS`/`SANDBOX` |
