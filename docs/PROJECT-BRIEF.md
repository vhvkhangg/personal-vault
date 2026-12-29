---
type: project-brief
project: personal-vault
status: approved
version: 0.2
updated: 2026-11-24
---

# Project Brief — Personal Vault

## 0. Ghi chú

- Đây là **nguồn sự thật** của dự án. Mọi quyết định ở Giai đoạn 0 được chốt ngày 2026-11-24.
- Quyết định thay đổi thì sửa file này (chỉ ghi chỗ cần sửa), không tạo file "quyết định" riêng.
- Từ Phase 1 file nằm ở `docs/PROJECT-BRIEF.md`. `CLAUDE.md` chỉ trỏ tới file này, không chép lại nội dung.
- Ký hiệu: [KC] đã kiểm chứng, [SL] suy luận, [GĐ] giả định, [ƯT] ước tính.

---

## 1. Tổng quan

| Mục | Nội dung |
|:---|:---|
| Tên dự án | Personal Vault (repo `personal-vault`, private) |
| Mục tiêu | Nơi lưu trữ những thứ tôi thích và thông tin cá nhân, mở rộng dần theo nhu cầu |
| Người dùng | Chỉ một mình tôi |
| Vấn đề cần giải quyết | Thông tin sở thích nằm rải rác: khó tra xem đã có chưa (truyện, phim, tài khoản đã follow hay chưa…), khó tìm lại, khó nhận gợi ý |
| Tầm nhìn | Vibe code 100% một project cá nhân: Claude viết toàn bộ code, tôi quyết định. Cần gì thì thêm chức năng (ví dụ: kiểm tra một ID/tên Douyin đã quyết định follow hay chưa; biến markdown Obsidian thành web đẹp, dễ đọc) |
| "Thành công" nghĩa là | Các chức năng tôi yêu cầu chạy được, đúng quy tắc riêng tư, dễ thêm chức năng mới |

### Không làm (non-goals)

- Nhiều người dùng, app mobile, truy cập qua internet hay LAN, truy cập từ điện thoại.
- Lưu tên hoặc nội dung từng chương của truyện.
- Lập chỉ mục OCR, PDF, Office (RAG chỉ đọc markdown).
- ID ngoài (Douban, TMDB…) để kiểm trùng truyện/phim.
- Chuyển đổi tiếng Trung sang Hán Việt.
- Chuyển dữ liệu từ hệ thống cũ.

---

## 2. Nguyên tắc và ưu tiên

| Hạng | Tiêu chí |
|:---:|:---|
| 1 | Ít lỗi, an toàn |
| 1 | Dễ bảo trì, dễ mở rộng, dễ hiểu. Áp dụng SOLID/KISS/DRY/YAGNI, Clean Code, Clean Architecture, Design Pattern **ở mức cần thiết**, không máy móc |
| 2 | Tiết kiệm token và hạn mức. Không cực đoan: không đánh đổi chất lượng, test, review hay giao diện đẹp để tiết kiệm token |
| Không quan trọng | Tốc độ ra tính năng |
| Không quá quan trọng | Hiệu năng khi chạy |

| Mục | Nội dung |
|:---|:---|
| Thời gian phát triển chấp nhận được | Không quan trọng |
| Mức tự chủ của AI | Full Access, trừ danh sách "phải xin phép" ở mục 11 |
| Ngôn ngữ | Trao đổi bằng tiếng Việt. Code, comment, commit, tài liệu kỹ thuật bằng tiếng Anh |

---

## 3. Môi trường chạy

Chạy **native, không dùng Docker**. Lý do: dùng SQLite nên không có dịch vụ nào cần đóng container. Docker Desktop trên Windows còn tốn RAM cho VM WSL2, bind-mount thư mục vault từ NTFS thì chậm, và sự kiện theo dõi file không truyền vào container được. Theo tài liệu Docker [KC], Windows Home chỉ chạy được Linux container. App là một tiến trình Python, mở bằng trình duyệt tại `127.0.0.1`.

| | Máy bàn (đầy đủ) | Laptop |
|:---|:---|:---|
| Model | Máy ráp, mainboard Gigabyte Z390 GAMING X [KC] | ASUS Vivobook X1405VA [KC] |
| Hệ điều hành | Windows 11 Pro, build 26300 [KC] | Windows 11 Home Single Language 26H2, build 26300, nhánh phát hành thường `ge_release`, **không phải Insider** [KC] |
| CPU / RAM / GPU | i5-9600K (6 nhân), 16 GB RAM, RTX 2070 8 GB [KC] | i5-13500H, 15,6 GB RAM, **chỉ có Intel Iris Xe, không có GPU rời** [KC] |
| Dung lượng ổ trống | ~80 GB (2026-12-21) [KC] | ~155 GB [KC] |
| Có luôn bật không | Không | Không |
| Cách chạy | Native: `uv` + Python, waitress; Ollama bản native | Như máy bàn |

- Dùng ngoài nhà, offline: app chạy đầy đủ khi offline. Chỉ đồng bộ và media trên Drive cần mạng (Drive for desktop tự xếp hàng chờ).
- Phát triển chủ yếu trên máy bàn (từ 2026-12-21); trước đó trên laptop.
- Dữ liệu app (DB, cache media, khóa) nằm ở `%LOCALAPPDATA%\PersonalVault`, ngoài repo.

---

## 4. Dữ liệu và quyền riêng tư

### 4.0 Chỉ giấu NSFW (2026-12-22, thay cách chia PUBLIC/PRIVATE)

Mọi thứ hiện bình thường, kể cả tài chính, người quen, thông tin của chính tôi và nhật ký. Chỉ **NSFW** được giấu, để người khác nhìn màn hình không thấy. Lý do đổi: ít khi dùng app ở nơi công cộng, còn cách cũ phức tạp và dễ sinh lỗi hiếm. **Cả hai máy đều giữ đầy đủ dữ liệu**. Thiết kế và các bước chuyển đổi: `docs/plans/nsfw-only.md`.

### 4.1 Quy tắc

- Đánh dấu NSFW được cho truyện, phim, người, tài khoản và bộ sưu tập. Ảnh theo mục chứa nó.
- Mục NSFW nằm trong **một phần riêng**, mở bằng **PIN 6 số** (khác mật khẩu đăng nhập). Tự khóa sau **10 phút** không thao tác. Có nút khóa ngay.
- Trang thường không bao giờ hiện NSFW, dù đã nhập PIN: danh sách, chi tiết, tìm kiếm, gợi ý gõ, số đếm, thumbnail, export, câu trả lời AI, liên kết.
- Phần NSFW có danh sách, tìm kiếm, thùng rác và export riêng, **không có hỏi AI**; AI không đọc, không lưu gì từ mục NSFW.
- Chỉ thêm, đánh dấu hoặc bỏ dấu NSFW được khi đã nhập PIN.
- Kiểm trùng ở trang thường mà trùng với mục NSFW thì chỉ hiện "Đã có trong mục NSFW".
- NSFW đồng bộ như một thay đổi bình thường: máy kia có thể còn hiện mục đó đến lần đồng bộ tới. Từ lần đó mục được ẩn ngay, kể cả khi hai máy cùng sửa và tôi chưa chọn bản nào (2026-12-24).
- Tag hay nhóm tag chưa mục nào dùng mà tên do máy kia đặt: chỉ hiện khi có PIN, tới khi một mục thường dùng nó (2026-12-24).
- URL chỉ chứa UUID, không chứa tiêu đề.
- Bộ lọc đặt ở **một chỗ duy nhất** (selectors).

### 4.4 Mã hóa, sao lưu, khôi phục (đơn giản)

- **Một passphrase chung do tôi nhập**, mã hóa theo chuẩn age/scrypt. Dùng cho gói đồng bộ, bản sao lưu và mọi media (mọi ảnh đều mã hóa, cả ảnh PUBLIC; chủ dự án chốt 2026-12-14).
- Mỗi máy nhập passphrase một lần, lưu vào Windows Credential Manager qua `keyring`.
- Tôi tự cất passphrase trong Google Password Manager hoặc Bitwarden, và chép thêm một bản ra giấy. Quên passphrase là mất bản sao lưu. (Thay 2026-12-21: app tự tạo và giữ chìa khóa, xem mục 11. Từ 2026-12-24 chìa khóa là cặp khóa age X25519, không còn passphrase hay scrypt.)
- Sao lưu: mỗi ngày chạy `VACUUM INTO` → mã hóa → `PV-Backup/` trên Drive. Giữ 14 bản theo ngày và 12 bản theo tháng.
- Khôi phục: có lệnh khôi phục. Bộ test tự động khôi phục vào DB tạm. Diễn tập khôi phục tay một lần mỗi phase lớn.
- Mã hóa ổ đĩa: không bắt buộc.

---

## 5. Đồng bộ hai máy

| Mục | Nội dung |
|:---|:---|
| Hướng | Hai chiều, **đối xứng, đầy đủ dữ liệu**. Không lọc NSFW |
| Đơn vị đồng bộ | Gói thay đổi (change bundle). Mỗi thay đổi là toàn bộ bản ghi sau khi sửa, kèm `base_rev`. Snapshot đầy đủ chỉ dùng khi khởi tạo hoặc khôi phục một máy |
| Nơi trung gian | Thư mục `PV-Sync/` trong Google Drive for desktop. File bất biến, tên `<máy>-<số thứ tự>.age`. **Không bao giờ** đồng bộ file SQLite đang mở |
| Khi nào đẩy/kéo | Lúc mở app, khi bấm nút "Đồng bộ", và mỗi 15 phút khi app đang mở. Hai máy không cần bật cùng lúc |
| Mã hóa | Passphrase chung (mục 4.4) |
| Áp dụng | ID UUIDv7. Bản ghi tại chỗ chưa đổi kể từ `base_rev` thì áp dụng, đã đổi thì đưa vào hàng chờ xung đột. Tất cả trong một transaction |
| Laptop có được ghi không | Có, như máy bàn |
| Xung đột | **Hỏi tôi chọn tay.** Hiện hai bản cạnh nhau theo từng trường, chọn A/B hoặc từng trường. Một máy xóa, máy kia sửa cũng là xung đột. Không tự ghi đè |
| Kiểm tra | Test kịch bản: cả hai cùng sửa, xóa vs sửa, đổi mức nhạy cảm, gói đến không theo thứ tự, gói trùng |
| Media | File nằm trong thư mục Drive (`PV-Media/`), đường dẫn tương đối tính từ mã ảnh. Mọi ảnh đều được mã hóa (chủ dự án chốt 2026-12-14), nên Explorer và Drive web không hiện được thumbnail |
| Dung lượng media ước tính | < 20 GB [ƯT] |

---

## 6. Chức năng

### 6.1 Danh sách module

| Module (app Django) | Gồm | Ưu tiên | Phase |
|:---|:---|:---:|:---:|
| `users` | Đăng nhập, PIN, chế độ riêng tư | P0 | 2 |
| `vault` (nền) | Entry gốc, mức nhạy cảm, tag, rating, favorite, thùng rác, tên + kiểm trùng, tìm kiếm FTS, dữ liệu tham chiếu (quốc gia, ngôn ngữ, tiền tệ). Gộp Vault + Search + Reference cũ | P0 | 2 |
| `fiction` | Truyện chữ/tranh/manhua/manhwa/webtoon… | P0 | 3 |
| `film` | Phim lẻ/bộ/anime… | P0 | 3 |
| `portability` | Export markdown cho AI; import `.md` có cấu trúc, CSV, JSON | P0 | 3 (export), 7 (import) |
| `people` | Person kèm quan hệ với tôi, Account (sổ quyết định follow). Gộp People + Account + phần quan hệ của Personal | P0 | 4 |
| `sync` | Đồng bộ + sao lưu | P0 | 5 |
| `finance` | Tài chính | P0 | 6 |
| `feed` | RSS/Atom | P1 | 7 |
| `location` | Địa điểm | P1 | 7 |
| `media` | Metadata ảnh và tệp | P1 | 7 |
| `knowledge` | Ghi chú markdown có tag | P1 | 7 |
| `collection` | Danh sách có thứ tự gồm nhiều loại mục | P1 | 7 |
| `reader` | Biến vault Obsidian thành web đẹp | P1 | 8 |
| `assistant` | RAG | P1 | 8 |
| Dashboard | Thẻ và biểu đồ | — | 9 (UI) |
| `journal` | Nhật ký. Không bắt buộc mỗi ngày một bài; một ngày có thể có nhiều bài | P2 | 10 |
| `music`, `shopping`, `software`, `vocabulary` | Như repo cũ, chốt chi tiết trong spec | P2 | 10 |

- "Thông tin cá nhân của tôi" (giấy tờ, sức khỏe…) là một Person được đánh dấu là chính tôi.
- Tên app Django là **vĩnh viễn** (migration gắn với tên này). Đổi tên phải xin phép.

### 6.2 Chi tiết module (mặc định; chi tiết trường dữ liệu chốt trong `docs/modules/<module>.md` khi làm slice)

- **Kiểm trùng (dùng chung):**
  - Nhập ID hoặc tên tiếng Việt, Trung hoặc Anh.
  - Bảng tên lưu tên + ngôn ngữ + tên đã chuẩn hóa (NFC, không phân biệt hoa/thường, bỏ dấu câu). Bí danh cũng là tên.
  - Khớp chính xác thì báo "đã có". Gần giống (FTS5: `unicode61` cho tiếng Việt, `trigram` cho tiếng Trung) thì báo "có thể trùng".
  - Truyện/phim không dùng ID ngoài. Không quy đổi giản thể ↔ phồn thể.
- **Fiction:**
  - Tên (Việt, gốc, Anh) và bí danh; định dạng; quốc gia; năm; tác giả (Person).
  - Số chương; tiến độ dạng text tự do (ví dụ "15.5", "Extra 2"); trạng thái phát hành; trạng thái đọc.
  - Rating, review, poster, cờ NSFW.
  - **Tag/trope**: kết HE/BE/OE, 1v1, bối cảnh (cổ trang…), thể loại. Câu hỏi "truyện HE, 1v1, cổ trang" trả lời chủ yếu bằng lọc tag.
- **Film:** giống Fiction (cùng base `Work`), với định dạng phim lẻ/bộ/anime…, số tập và số mùa, đạo diễn và diễn viên (Person).
- **People/Account (sổ quyết định follow):**
  - Mỗi Account gồm: nền tảng; ID/handle; nhiều tên (tên trên nền tảng, tên thấy ở post…); avatar hoặc ảnh chụp (tùy chọn).
  - Quyết định: **Đã follow / Không follow / Đang cân nhắc / Đã unfollow**, kèm lịch sử ngắn (trạng thái, ngày), lý do, nơi thấy (link post).
  - Có thể liên kết với một Person nếu cùng một người có nhiều tài khoản.
  - Ô kiểm tra nhanh: dán ID hoặc tên → hiện huy hiệu quyết định. Không có thì có nút "Thêm" đã điền sẵn.
  - Nền tảng nạp sẵn: Douyin, TikTok, Facebook, Instagram, Weibo, Xiaohongshu, Bilibili, YouTube, X. Tôi tự thêm được.
  - Quy tắc định danh giữ từ repo cũ: tài khoản phải có ít nhất một trong username, external_id, url; unique theo (nền tảng, external_id).
- **Finance:**
  - Sổ cái: số dư = số dư đầu + các bút toán đã ghi.
  - Nhiều ví, nhiều tiền tệ; thu/chi/chuyển (chuyển khác tiền tệ thì ghi tỷ giá); danh mục; báo cáo tháng.
  - Ngân sách và giao dịch định kỳ để sau.
- **Feed:** nguồn RSS/Atom, đọc và lưu bài. Nguồn cụ thể chưa có.
- **Location:** tên, địa chỉ, tọa độ, loại, ảnh, đánh giá.
- **Knowledge:** ghi chú markdown có tag. **Collection:** danh sách có thứ tự, chứa được nhiều loại mục.
- **Journal:** bài có ngày, một ngày nhiều bài được.
- **Export markdown cho AI:** mỗi loại một file, dạng bảng gọn với các trường chính. Không kèm NSFW; NSFW export từ phần riêng của nó.
- **Import:** nhập tay; template CSV/JSON; file `.md` có cấu trúc (frontmatter + các mục). Luồng chung: preview → kiểm trùng → ghi. Giữ nguyên frontmatter lạ.
- **Reader:**
  - Hiển thị: wikilink, callout, bảng, mermaid, KaTeX, mục lục, backlink, xem trước khi rê chuột, cây thư mục, tìm kiếm.
  - Dùng được cho mọi thư mục vault được cấu hình, bắt đầu từ Ideaverse.
  - Render ở server bằng **cùng parser với RAG**, để trích dẫn RAG mở đúng heading trong Reader.

### 6.3 Luồng người dùng quan trọng

1. **Kiểm tra follow:**
   - Thấy ID/tên ở một post → dán vào ô kiểm tra → app hiện quyết định cũ.
   - Nếu chưa có: tạo mới → chọn quyết định và lý do.
2. **Thêm truyện:** nhập tên → app kiểm trùng ngay khi gõ → nhập các trường → lưu.
3. **Phần NSFW:** bấm vào mục NSFW → nhập PIN → xem, thêm, sửa → bấm khóa hoặc để yên 10 phút → phần đó đóng lại.
4. **Đồng bộ:** mở app → app tự đẩy và kéo gói → nếu có xung đột thì app hiện danh sách để tôi chọn.
5. **Hỏi RAG:** gõ câu hỏi → job chạy nền có thanh tiến độ → câu trả lời kèm trích dẫn bấm được.
6. **Đọc Ideaverse:** mở Reader → duyệt cây thư mục, bấm wikilink, xem backlink.

---

## 7. Dữ liệu nguồn và nhập liệu

| Mục | Nội dung |
|:---|:---|
| Vault Obsidian | Ideaverse ở `%USERPROFILE%\Downloads\Ideaverse` (đường dẫn cấu hình qua `IDEAVERSE_PATH`). Là repo git riêng, **không đưa vào cây thư mục project**. App và Claude chỉ đọc |
| Nội dung | Worldbuilding cho một vũ trụ fanfic dựa trên Overlord: hệ thống sức mạnh, danh mục thực thể, nhân vật, lãnh địa, thế giới, cốt truyện [KC] |
| Cấu trúc | Khoảng 250 file `.md`, 42,9 nghìn từ, 260 KB. `CORE/` (201 note: Hệ Thống, Danh Mục, Nhân Vật, Lãnh Địa, Thế Giới, Cốt Truyện), `IDEAS/`, `REFERENCE/`, `SANDBOX/`, `TEMPLATES/`, `DOCS/`, `.agents/`, `scripts/` [KC] |
| Frontmatter | Chỉ 15/201 note CORE có frontmatter (`type`, `tags`, `status`, `version`, `category`…). Metadata chủ yếu lấy từ **đường dẫn thư mục** [KC] |
| Cú pháp | 380 wikilink, 50 callout (lẫn hoa/thường), 63 thẻ HTML, 12 khối `$$`, 2 mermaid. Không có embed, dataview hay block ref [KC] |
| Quy ước chương (mới) | Mỗi chương là một note trong `CORE/Cốt Truyện/…`, có `chapter: <số>` trong frontmatter. Note nhân vật có `aliases` |
| Dữ liệu cần chuyển từ hệ thống cũ | Không |
| Nguồn nhập khác | RSS/Atom (Feed); CSV, JSON, `.md` có cấu trúc (Import) |
| Trùng lặp và dữ liệu lỗi | Đi qua bước preview và kiểm trùng trước khi ghi. Lỗi thì báo theo từng dòng, không ghi một phần |

---

## 8. Tìm kiếm và RAG

**Đổi ngày 2026-12-27** (chi tiết: [before-ui.md](plans/before-ui.md); bảng dưới mô tả bản đang chạy cho tới khi bản mới xong): Trợ lý dùng Gemini API bản trả tiền, được gửi dữ liệu ra ngoài trừ mục NSFW; đọc mọi phần của app; không cần trả lời khi mất mạng; có lịch sử hội thoại; trả lời trong 10 phút. Tìm không dấu: có (gõ "ngot" ra "ngọt"). Tìm toàn app không gồm Obsidian; Obsidian có ô tìm riêng.

| Mục | Nội dung |
|:---|:---|
| Mục tiêu | Gợi ý truyện, phim, địa điểm giống với yêu cầu; trả lời câu hỏi về Ideaverse; có trích dẫn nguồn |
| Ngôn ngữ nội dung | Tiếng Việt và Hán Việt |
| Tìm kiếm không dấu | Không cần |
| Chạy ở đâu | Cục bộ trên cả hai máy. Máy bàn dùng GPU RTX 2070: Ollama hỗ trợ compute capability 7.5 với driver ≥ 550 [KC]. Laptop chạy CPU. **Không gửi dữ liệu lên LLM cloud** |
| Embedding | Mặc định `bge-m3` (567M tham số, 1,2 GB, 8K ngữ cảnh, hơn 100 ngôn ngữ); dự phòng `qwen3-embedding:0.6b` [KC]. Chọn cuối cùng bằng bộ câu hỏi đánh giá |
| LLM | Chọn ở phase RAG bằng bộ khoảng 20–30 câu hỏi tiếng Việt. Ứng viên nền: `qwen3:8b` (5,2 GB) cho máy bàn, `qwen3:4b` (2,5 GB) cho laptop [KC kích thước] |
| Cách truy xuất | Kết hợp BM25 (FTS5) và vector (lưu BLOB trong SQLite, tìm vét cạn bằng numpy), lọc theo tag/metadata, mở rộng theo wikilink một bước. Chưa dùng reranker, không cài torch. Mỗi máy tự dựng chỉ mục; chỉ mục lưu mức nhạy cảm của từng chunk, ở chế độ PUBLIC chỉ truy xuất chunk PUBLIC |
| Phạm vi lập chỉ mục | Truyện, phim, địa điểm, Ideaverse (chỉ `CORE/`; `IDEAS`/`SANDBOX` gắn nhãn "chưa canon"; loại `TEMPLATES`, `.agents`, `AGENTS.md`), file ngoài tôi đưa vào (chỉ markdown) |
| Trích dẫn nguồn | Bắt buộc. Prompt buộc model chỉ trả lời từ nguồn, để tránh bịa theo kiến thức Overlord có sẵn trong model |
| Thời gian | Mục tiêu < 1 phút trên máy bàn, < 5 phút trên laptop. Cắt cứng ở 15 phút. Chạy thành job nền có tiến độ |

**Câu hỏi mẫu**

1. "Tìm 1 bộ truyện HE, 1v1, cổ trang": lọc tag, rồi xếp hạng theo ngữ nghĩa trên mô tả và review.
2. "Nhân vật này xuất hiện lần đầu ở chương nào của Cốt Truyện": **tra cứu xác định**, tức là tìm chương có số `chapter` nhỏ nhất mà nội dung có wikilink tới nhân vật hoặc có tên/bí danh của nhân vật. LLM chỉ viết lại câu trả lời, kèm trích dẫn.
3. "Cho tôi thông tin của nhân vật này": note nhân vật cộng các note liên kết một bước.

---

## 9. Giao diện

- Làm sau khi xong backend và RAG (phase 9). Trước đó dùng **Django admin** để thao tác dữ liệu.
- Giao diện tiếng Việt, đẹp và trực quan. Phong cách và bố cục chốt ở phase UI.
- Stack: React + Vite + TypeScript + Tailwind + shadcn/ui. Kiểu TypeScript sinh từ OpenAPI.
- Cần có: thẻ poster, bộ lọc, ô kiểm trùng nhanh, dashboard có biểu đồ, Reader markdown (chỉ xem, không soạn), màn hình giải quyết xung đột, nút và phím tắt chế độ riêng tư.
- **App Windows, không dùng trình duyệt** (chủ dự án, 2026-12-01): giao diện React hiển thị trong một cửa sổ app riêng (đề xuất pywebview, dùng WebView2 có sẵn trong Windows 11), lõi Python chạy trong cùng tiến trình; đóng cửa sổ là dừng app. Chạy thử pywebview trên phiên bản Python đang dùng rồi mới chốt, ghi ADR. Trước phase 9 vẫn mở Django admin bằng trình duyệt.
- Trong app: trạng thái đồng bộ luôn hiện; khi đóng app, nếu còn thay đổi chưa gửi thì tự gửi rồi mới thoát, kèm nhắc xem Google Drive đã tải lên xong chưa trước khi tắt máy.
- Font Monaspace, có ligature (chủ dự án, 2026-12-21; Claude chọn họ nào cho chỗ nào, ví dụ Xenon và Krypton). Cần bản ≥ 1.400, bản đầu tiên hỗ trợ tiếng Việt (GitHub Releases, 2026-03-28); giấy phép OFL-1.1; font nằm sẵn trong app, không tải từ mạng.
- Đầu phase 9: dựng thử 2–3 hướng thiết kế (màu, kiểu chữ, bố cục thẻ poster) để chủ dự án chọn, rồi trang mẫu HTML bấm thử được cho các luồng chính, sửa tới khi ưng mới viết React (2026-12-24). Thêm thư viện hiệu ứng chuyển động và biểu đồ; phiên bản chốt lúc đó.

---

## 10. Công nghệ

Phiên bản thực tế đang dùng nằm ở `docs/tech-stack.md` (có thể khác bảng dưới vì quy tắc tuổi bản phát hành). Phiên bản kiểm ngày 2026-11-24 từ PyPI, npm, python.org, nodejs.org, GitHub Releases và docs chính thức [KC]. Nguyên tắc: chọn bản stable mới nhất, stable là ưu tiên số 1; tránh bản ra chưa tới 1 tuần nếu có bản patch cũ hơn, trừ bản vá bảo mật (2026-12-21, trước đó là 2 tuần). Khi cài sẽ kiểm lại (`/version-check`) và ghi vào `docs/tech-stack.md`.

| Lớp | Lựa chọn | Trạng thái | Lý do hoặc ràng buộc |
|:---|:---|:---:|:---|
| Ngôn ngữ backend | Python 3.14.10 | Chốt | Một ngôn ngữ cho app, RAG, import, sync. Chưa dùng 3.15 (3.15.0 ra 2026-10-09; django-stubs mới hỗ trợ tới 3.14) |
| Framework backend | Django 6.1.3 | Chốt | Có sẵn auth Argon2, session, CSRF, form validation, migration, admin. Hỗ trợ Python 3.12–3.15 |
| Cơ sở dữ liệu | SQLite (bản đi kèm Python; bản mới nhất 3.54.1), chế độ WAL | Chốt | Một file, không cần server, sao lưu dễ, có FTS5. Một người dùng nên không cần Postgres. Code đi qua ORM để có thể đổi sau |
| ORM và migration | Django ORM + migrations | Chốt | `makemigrations --check` trong `/check`; migration phải chạy được chiều xuôi và chiều ngược |
| API và tài liệu API | django-ninja 1.8.0 (OpenAPI tự động) | Chốt | Làm API trước |
| Frontend | React 19.3.1 + Vite 8.3.8 + TypeScript (7.0.2 nếu eslint/plugin đã tương thích, không thì 6.0.x); Node LTS v26.13.1 chỉ dùng để build | Đề xuất | Chốt phiên bản ở phase UI |
| Thư viện UI | Tailwind 4.3.5 + shadcn/ui (CLI 4.23.0); TanStack Query 5.x | Đề xuất | Chốt ở phase UI |
| Biểu đồ | Recharts 3.x (qua chart của shadcn) | Đề xuất | 3.11.1 ra 2026-11-23, nên ghim bản patch cũ hơn |
| Markdown | markdown-it-py 4.3.0 + mdit-py-plugins 0.7.0; nh3 0.3.8 để làm sạch HTML; mermaid 12.3.0 và KaTeX 0.19.1 ở client | Chốt | Một parser dùng chung cho Reader và RAG |
| Tìm kiếm | SQLite FTS5 (`unicode61` + `trigram`) + bảng tên đã chuẩn hóa | Chốt | Không dựng search engine riêng |
| RAG / embedding | Ollama (bản mới nhất v0.40.18 ra 2026-11-24, ghim bản cũ hơn 1–2 tuần), ollama-python 0.6.3, bge-m3, numpy 2.5.5 | Chốt (LLM chốt ở phase 8) | Không cài torch, không dùng vector DB (sqlite-vec mới ở 0.1.9) |
| Xác thực | Django auth + session, argon2-cffi 25.1.0; PIN cho chế độ riêng tư | Chốt | Chỉ bind `127.0.0.1`. Không dùng JWT. Không có OAuth trong app |
| Lưu trữ media | Thư mục Google Drive for desktop; media PRIVATE mã hóa | Chốt | Google Drive for desktop lo đăng nhập Google, nên app không cần OAuth |
| Mã hóa | pyrage 1.4.0 (age; kiểm hỗ trợ passphrase ở phase 5) + keyring 25.7.0 | Đề xuất | Một passphrase chung |
| RSS | feedparser 6.0.14 | Chốt | |
| Build và quản lý gói | uv 0.13.9 | Chốt | Có lockfile, tự cài được Python |
| Kiểm tra kiểu, lint | ruff 0.17.6 (bật thêm nhóm `S` bảo mật và `T20` cấm print), mypy 2.4.1 + django-stubs 6.1.2, import-linter 2.17 (kiểm quy tắc phụ thuộc), pip-audit 2.10.1 | Chốt | |
| Kiểm thử | pytest 9.2.0, pytest-django 4.14.0, pytest-cov 7.1.0, hypothesis 6.170.17; Playwright 1.65.x (phase UI) | Chốt | Không dùng factory-boy (bản cuối 3.3.3 từ 02/2025); hàm factory tự viết là đủ |
| Triển khai | Native Windows: waitress 3.0.2 + whitenoise 6.12.0, mở bằng shortcut `.cmd` | Chốt | Không dùng Docker (Docker Desktop 4.100.1 chỉ ghi nhận để tham khảo) |
| CI | GitHub Actions `windows-latest` chạy `scripts/check.py` | Chốt | Lưới an toàn thứ hai sau `/check` |

### 10.1 Cấu trúc thư mục (khó đổi về sau, đổi phải xin phép)

```
personal-vault/
├─ CLAUDE.md · README.md · pyproject.toml · uv.lock · .python-version
├─ .env.example · .gitignore · .gitattributes (LF)
├─ .github/workflows/check.yml
├─ .claude/   settings.json · rules/ · skills/ · agents/ · hooks/
├─ backend/
│  ├─ manage.py
│  ├─ config/    settings/{base,prod,dev,test}.py · urls.py · api.py · wsgi.py
│  ├─ shared/    hàm thuần không có model: id, chuẩn hóa chữ, mã hóa, đồng hồ
│  ├─ tests/     test xuyên module: quét canary riêng tư, kiểm kiến trúc
│  └─ apps/
│     ├─ users/ vault/ people/ fiction/ film/ finance/ feed/ location/ media/
│     ├─ knowledge/ collection/ journal/ music/ shopping/ software/ vocabulary/
│     ├─ reader/ assistant/ portability/ sync/
│     └─ <app>/  models.py · services.py · selectors.py · adapters.py · api.py
│                · schemas.py · admin.py · migrations/ · tests/
├─ frontend/     (phase UI; e2e/ nằm trong này)
├─ scripts/      check.py · start.cmd
└─ docs/         PROJECT-BRIEF · PROGRESS · roadmap · glossary · architecture
                 · data-model · privacy · sync-backup · tech-stack · workflow
                 · adding-a-module · modules/ · plans/ · adr/
```

Các quyết định khó đổi, ghi thành ADR ở Phase 1:

1. Tên app Django là vĩnh viễn.
2. Custom user model có từ migration đầu tiên.
3. Mọi khóa chính là UUIDv7 (kiểm `uuid.uuid7()` của Python 3.14 ở Phase 1).
4. Mọi mục dữ liệu chính kế thừa bảng `Entry` chung (Django multi-table inheritance). Tag, mức nhạy cảm, thùng rác, collection, tìm kiếm, sync và Reader đều bám vào `Entry`. Bản ghi con là model thường thuộc về một Entry. Không dùng GenericForeignKey.
5. Mỗi app chia lớp `api → services/selectors → models`, hệ thống ngoài nằm sau adapter (Protocol). Giữa các app chỉ gọi services/selectors. Không có logic nghiệp vụ trong view, schema, admin hay signal. import-linter kiểm tra tự động.
6. Repo có `backend/` và `frontend/`. Thư mục dữ liệu nằm ngoài repo.
7. Giữ đường dẫn ngắn và bật `git config core.longpaths true`. Repo cũ bị lỗi checkout trên laptop [KC], nhiều khả năng do đường dẫn quá dài [SL].

---

## 11. Quy trình làm việc với AI và harness

| Mục | Nội dung |
|:---|:---|
| Phân vai (2026-12-21) | Claude Code viết spec, plan, tự gọi Antigravity CLI (Gemini) để viết code, review, chạy check, commit, push, giữ tài liệu và harness; tôi không copy prompt nữa. Claude tự chạy vòng code → review → sửa tới khi hết lỗi nặng (bỏ giới hạn 3 vòng, 2026-12-21), chỉ hỏi khi bế tắc, vẫn dừng để tôi duyệt spec và các việc phải xin phép. Codex chỉ dùng GPT-6.3-Astra để review tới khi hết gói (27 và 29/12/2026), hết hạn mức 5 giờ thì báo tôi đổi tài khoản. Model, mức suy nghĩ và việc mở phiên CLI mới do Claude chọn. Tiêu chí: token dùng hiệu quả, không phải ít nhất. Từ 2026-12-22 tới 2027-01-03 (Anthropic tăng gấp đôi hạn mức): một phiên Claude Code riêng viết code, không chờ hạn mức của Antigravity hay Codex. Chi tiết: `docs/workflow.md` (trước đó, từ 2026-12-08, Codex viết code) |
| Sửa trước Phase 9 (2026-12-21) | Tôi duyệt danh sách `docs/plans/pre9-review.md`: quy trình mới → 16 lỗi nhỏ → Phase 9 → 10 việc đồng bộ và khôi phục (xong trước khi nhập dữ liệu thật). Quyết định: ví đã có giao dịch không xóa được, chỉ "Đóng ví" (thay quyết định 2026-12-13); loại tiền của ví khóa từ lúc tạo; mục hoặc ảnh máy kia đã đặt Riêng tư thì ẩn ngay, dù thay đổi còn chờ xung đột hoặc thiếu gói; đổi địa chỉ nguồn tin thì ẩn bài cũ chưa lưu, giữ bài đã lưu; khóa ảnh nằm trong bản sao lưu hằng ngày (thay 2026-12-25: ảnh khóa bằng chính chìa khóa đồng bộ, không còn khóa ảnh riêng), thêm bản chép ảnh sang ổ khác nếu có |
| Thứ tự mới (2026-12-21) | Tối ưu hiệu năng trước hết (có RAG nên tốn tài nguyên) → chuông báo treo → so các module với dự án mã nguồn mở nhiều sao, lấy mọi ý tốt có lý do, không giới hạn số lượng → 10 việc đồng bộ và khôi phục → Phase 9 chỉ khi tôi bảo bắt đầu. Không gấp: đây là project cá nhân. Repo để public để chạy GitHub Actions. |
| Sao lưu, đồng bộ, khôi phục (2026-12-21) | Tôi giao Claude toàn quyền thiết kế, với hai nguyên tắc: (1) mất hay quên chìa khóa không bao giờ được làm mất dữ liệu, thà lộ còn hơn mất, không cần bảo mật nhiều lớp; (2) tôi hiểu cách dùng chỉ qua giao diện, không viết file hướng dẫn cho phần này (giao diện vẫn ở Phase 9, backend chuẩn bị trước). Vì vậy: app tự tạo chìa khóa và cất thêm một bản đọc được trên Google Drive của tôi, thay cho passphrase tự nhớ (mục 4.4). Tôi cũng duyệt: ẩn sớm khi thay đổi của máy kia còn chờ; không khóa PUBLIC sau khôi phục; đổi định dạng gói và bản sao lưu ngay; bản chép ảnh sang ổ khác để sau. Chi tiết: `docs/plans/sync-safety.md` |
| Ưu tiên của tôi (2026-12-21) | Chất lượng và đúng yêu cầu trước hết; thời gian và token không thiếu, miễn dùng hiệu quả. Trải nghiệm tốt nhất: dễ hiểu, dễ dùng, không phải nhớ gì. Tôi không phải chuyên gia: chỗ nào chưa rõ thì cứ hỏi, thấy cách tốt hơn thì cứ gợi ý |
| Lỗi hiếm (2026-12-24) | Lỗi hiếm hoặc cực hiếm: sửa nếu tốn ít hay vừa token; tốn nhiều thì ghi chú, không sửa. Nếu nó xảy ra thật thì app chỉ cần báo thử lại; tôi chịu thử lại 1–2 lần, chỉ với lỗi hiếm và cực hiếm, không phải mọi lỗi (`docs/workflow.md` → Review protocol) |
| Khi nào tôi dùng thật (2026-12-24) | Tôi không dùng và không nhập dữ liệu cho tới khi cả project xong, từ backend đến frontend. Tới lúc đó, không cần giữ tương thích với dữ liệu, gói đồng bộ hay bản sao lưu của bản cũ |
| Kiểm tra cập nhật (2026-12-21) | Muốn có chức năng xem mọi công nghệ của project đã có bản mới chưa. Chỉ xem, không tự cập nhật (`docs/plans/ideas.md`) |
| Công cụ đã xét (2026-12-21) | `webapp-testing` (anthropics/skills): xét ở Phase 9. TokenEconomizer: thử có đo sau khi workflow mới ổn định. fastsh: chưa (mới ra, hook bảo vệ chưa bao được). Không dùng: Headroom (đứng giữa Claude và máy chủ), claude-mem (ghi mọi phiên), Freehand (alpha, không cách ly), task-observer bản đầy đủ (chỉ lấy ý tưởng, `/review` bước 6) |
| Các bước cho mỗi tính năng (slice) | Spec (`docs/modules/`) → tôi duyệt → plan (`docs/plans/`, ≤ 2 trang) → bên viết code (Claude Code riêng hoặc Antigravity) viết test trước cho quy tắc nghiệp vụ và riêng tư, rồi code, trong bản sao cách ly → Claude review độc lập → bên viết code sửa → Claude chạy check, push → Claude cập nhật tài liệu bị ảnh hưởng. Mỗi slice kết thúc bằng một thứ tôi dùng được (ít nhất qua Django admin) |
| Review độc lập | Agent `code-reviewer`; thêm `privacy-reviewer` khi diff chạm selectors, API, tìm kiếm, export, sync hoặc RAG. Dừng khi không còn finding mức blocker hay important; không giới hạn số vòng, bế tắc thì hỏi tôi (2026-12-21). Nit chỉ liệt kê một lần |
| Reviewer được nhận | Diff, spec và plan của slice, AGENTS.md và rules, lệnh check. **Không nhận**: lý giải của người code, lịch sử chat, dữ liệu thật, secret. Reviewer chỉ có quyền đọc (Read, Grep, Glob) |
| Quy tắc git | Chỉ Claude commit và push; code chỉ push sau khi review xong và check xanh (2026-12-21). Làm trên `main`, commit nhỏ. Chỉ tạo branch/worktree cho thay đổi rủi ro (migration lớn, đổi định dạng sync) |
| Định dạng commit | Conventional Commits 1.0, tiếng Anh |
| Kiểm tra bắt buộc trước khi báo xong | `uv run python scripts/check.py`: ruff format + lint, mypy, import-linter, `makemigrations --check`, pytest + coverage, pip-audit |
| Tiết kiệm token | Đọc tài liệu khi cần, không đọc cả bộ. Output lệnh chỉ in lỗi. Dùng subagent khi cần tìm kiếm rộng. Thu gọn ngữ cảnh ở ranh giới giữa các slice. Serena (tra code theo hàm/class): đã thử, tắt 2026-12-24 vì gần như không được dùng. Không cài Graphify (xét lại 2026-12-08 khi repo đã ~290 file: số tiết kiệm do họ tự công bố, tự sửa CLAUDE.md/AGENTS.md và thêm hook), không dùng Caveman (proxy chặn traffic, rủi ro), không dùng claude-mem (ghi lại mọi thứ kể cả dữ liệu riêng tư) |
| Việc phải xin phép trước | Thêm dependency; đổi quy tắc riêng tư hoặc định dạng sync; migration phá dữ liệu hoặc migration dữ liệu; xóa dữ liệu; gửi dữ liệu ra dịch vụ ngoài; force-push hoặc viết lại lịch sử; nâng phiên bản lớn; đổi cấu trúc thư mục hoặc tên app Django; cài công cụ, plugin, MCP |
| Cách báo cáo khi xong | Tối đa 10 dòng, tiếng Việt: đã làm gì, kết quả test, rủi ro còn lại, bước tiếp theo (ai làm, gõ gì) |
| Resume khi hết token | Cách chính: chờ reset rồi gõ "tiếp tục" trong cùng phiên. Dự phòng: `/resume` đọc `docs/PROGRESS.md`, xem `git status` và `git log`, rồi làm tiếp. PROGRESS được cập nhật ở mỗi ranh giới bước; mỗi bước xong mà check xanh thì commit ngay |

**Definition of Done**

- [ ] `/check` xanh, CI xanh.
- [ ] Test cho quy tắc nghiệp vụ và quyền riêng tư có trong slice, kể cả test canary nếu chạm dữ liệu.
- [ ] Review không còn blocker hay important.
- [ ] Spec, tài liệu và sơ đồ bị ảnh hưởng đã cập nhật. `docs/PROGRESS.md` đã cập nhật.
- [ ] Không có secret hay dữ liệu thật trong diff. Commit và push xong.

### 11.1 Harness (Phase 1 tạo)

| Loại | Thành phần |
|:---|:---|
| `AGENTS.md` | Hướng dẫn chung cho mọi agent (Antigravity và Codex đọc trực tiếp), chỉ trỏ tới docs và rules |
| `CLAUDE.md` | Nạp `AGENTS.md` (`@AGENTS.md`) và thêm phần riêng của Claude Code (spec, plan, review) |
| Rules (`.claude/rules/`) | `coding-principles.md` (luôn nạp) · `privacy.md` (luôn nạp) · `backend.md` (`backend/**`) · `testing.md` (file test) · `docs.md` (`docs/**`) · `frontend.md` (phase UI) |
| Skills (`.claude/skills/`) | `/slice`, `/implement` (gọi bên viết code), `/review`, `/resume`, `/check`, `/new-module`, `/privacy-audit`, `/migration-review`, `/version-check`. Skill do tôi gọi thì đặt `disable-model-invocation: true` |
| Agents (`.claude/agents/`) | `code-reviewer`, `privacy-reviewer`, chỉ có quyền đọc |
| Bên viết code | `scripts/implement.py` (bản sao cách ly `~/pv-agent`, sandbox của Antigravity hoặc danh sách lệnh được phép của Claude Code, chỉ nhận lại bản vá đã qua check) · hook `implementer_guard`, `claude_implementer_guard` · skills `.agents/skills/`: `implement-plan`, `fix-review` |
| Codex | `.codex/config.toml` (sandbox chỉ đọc, Context7, hook `guard_paths --codex`: chặn thay vì hỏi). Không dùng nữa từ 2026-12-29: hết gói |
| Hooks (Python, chạy trong Git Bash) | `guard_paths` (PreToolUse: chặn ghi vào Ideaverse, thư mục dữ liệu, `.env`; hỏi lại trước khi sửa migration đã commit) · `format_file` (PostToolUse: ruff) · `session_start` (in phần "đang làm / tiếp theo" của PROGRESS + `git status`) · `pre_compact` (nhắc cập nhật PROGRESS) |
| Permissions (`.claude/settings.json`) | allow: `uv run`, các lệnh git thường. deny: `Read(./.env)`, `git push --force`, `git reset --hard`. Rule Bash không phải lớp bảo mật thật, nên vẫn cần hook chặn |
| Plugins | Bật: skill-creator, claude-md-management, frontend-design (cho phase UI). Còn lại thì tắt, kể cả Superpowers (2026-12-24: quy trình riêng ở `docs/workflow.md` đã thay nó) |
| MCP | Context7 (tài liệu thư viện mới nhất; chỉ gửi tên thư viện và chủ đề) |
| Nguồn tham khảo | **Superpowers** (obra, MIT): vài ý cho quy trình riêng. **Ponytail** (DietrichGebert, MIT): bậc thang "thay đổi tối thiểu nhưng đầy đủ". **ECC** (affaan-m, MIT): chuyển thể có chọn lọc `django-verification`, `django-security`, `django-reviewer`, `security-reviewer`, `python-testing`, `django-tdd`, `database-migrations`, `strategic-compact`; giữ `react-patterns`, `rules/web/design-quality`, `frontend-design-direction`, `e2e-testing` cho phase UI. Không lấy: các hook Node, continuous learning, memory, 99 command. **Archify** (tt-a1i; v3.2.0 dùng MIT): sơ đồ tương tác |
| Sơ đồ | Chỉ dùng Mermaid nhỏ ngay trong tài liệu khi rõ hơn chữ. Bỏ thư mục `docs/diagrams/` (2026-12-21): tôi chưa từng mở |

### 11.2 Nguyên tắc code (nội dung của `.claude/rules/coding-principles.md`)

- **Thứ tự ưu tiên:** đúng và an toàn → dễ hiểu → dễ thay đổi → ngắn gọn.
- **KISS/YAGNI:** đi theo bậc thang Ponytail. Không viết code "để dành sau này".
- **DRY:** không chép lặp kiến thức (quy tắc nghiệp vụ, quy tắc riêng tư, validation chỉ ở một chỗ). Code giống nhau thì đến lần thứ ba mới gom lại.
- **SOLID:**
  - S: mỗi service là một use case; view phải mỏng.
  - O: mở rộng bằng registry ở chỗ chắc chắn sẽ thêm biến thể (định dạng import, nền tảng, nguồn RAG).
  - L: Fiction và Film giữ đúng hợp đồng của base `Work`.
  - I/D: hệ thống ngoài (Ollama, thư mục Drive, keyring, RSS, đồng hồ) nằm sau Protocol nhỏ; test dùng bản giả.
- **Clean Architecture ở mức Django:** như mục 10.1 điểm 5.
- **Clean Code:** tên tiếng Anh theo `glossary.md`; hàm ngắn, ít tham số; không có tham số cờ đổi hành vi; dùng enum thay chuỗi "ma thuật"; type hints đầy đủ; exception theo nghiệp vụ, không nuốt lỗi; comment giải thích *vì sao*; không để code chết.
- **Design Pattern:** chỉ dùng khi có vấn đề thật, và ghi tên pattern trong code.
  - Dự kiến dùng: Strategy/Registry (importer, exporter, bộ kiểm trùng), Adapter (Ollama, Drive, keyring), Template (`Work`), Facade (assistant).
  - Tránh: signal làm logic nghiệp vụ, Singleton toàn cục, Repository chồng lên ORM.

---

## 12. Bảo mật và an toàn

| Hạng mục | Quy tắc |
|:---|:---|
| Quản lý secret | `.env` không commit, có `.env.example`. Passphrase lưu trong Windows Credential Manager. Deny `Read(./.env)` đối với Claude |
| Làm sạch markdown hiển thị | Markdown cho phép HTML thô, và nội dung RSS hay file import có thể chứa `<script>`, `onerror=` hoặc link `javascript:` (XSS). Khi render phải lọc theo danh sách cho phép bằng nh3 |
| Log | Chỉ ghi ID, không ghi tiêu đề hay nội dung bản ghi PRIVATE. Không ghi passphrase, PIN hay token |
| Xác thực và phiên | Username + password, hash Argon2, session cookie HttpOnly và SameSite=Lax, CSRF bật, giới hạn số lần đăng nhập sai. PIN 6 số (hash) để mở PRIVATE. Đăng nhập Google chỉ nằm trong Google Drive for desktop |
| Truy cập từ xa | Không. Chỉ bind `127.0.0.1` |
| Kiểm thử rò rỉ PUBLIC/PRIVATE | Test canary: chèn chuỗi `CANARY-PRIVATE` vào mọi bản ghi PRIVATE trong dữ liệu test, rồi ở chế độ PUBLIC gọi **mọi** endpoint đã đăng ký và khẳng định không response nào chứa chuỗi đó. Property test (hypothesis) cho bộ lọc. Agent `privacy-reviewer` |
| Phụ thuộc | pip-audit trong `/check`. Bật Dependabot alerts trên GitHub (tôi tự bật) |

---

## 13. Chất lượng và kiểm thử

| Mục | Nội dung |
|:---|:---|
| Loại test và ngưỡng | Unit test cho quy tắc nghiệp vụ; integration test chạy trên SQLite thật (không mock DB). Coverage nhánh ≥ 90% cho `vault`, `users`, `sync` và phần riêng tư; ≥ 80% cho phần còn lại |
| Test hợp đồng API | Schema OpenAPI được sinh và kiểm trong test; client test của Django cho từng endpoint |
| E2E | Playwright cho 3–5 luồng chính ở phase UI (kiểm follow, thêm truyện, chế độ riêng tư, xung đột sync, hỏi RAG) |
| Test bắt buộc cho riêng tư và sync | Canary trên mọi endpoint; property test bộ lọc; kịch bản xung đột (cả hai sửa, xóa vs sửa, đổi mức nhạy cảm, gói đến không theo thứ tự, gói trùng); sao lưu → khôi phục; migration xuôi và ngược |
| Dữ liệu mẫu | Chỉ dữ liệu tổng hợp tự sinh. Không bao giờ dùng dữ liệu thật |
| Đánh giá RAG | Bộ khoảng 20–30 câu hỏi tiếng Việt có đáp án, chạy ở phase 8 để chọn model |

---

## 14. Lộ trình

| Giai đoạn | Mục tiêu | Đầu ra | Điều kiện hoàn thành |
|:---|:---|:---|:---|
| 0 | Chốt chức năng, công nghệ, quy trình, cấu trúc thư mục, harness | `CLAUDE.md`, brief v0.2, `docs/PROGRESS.md` | Không còn câu hỏi hay gợi ý (đạt 2026-11-24) |
| 1 | Repo, harness, tài liệu, khung chạy được | Repo private, `.claude/`, docs, ADR, khung Django, `check.py`, CI | `/check` và CI xanh trên khung rỗng; harness chạy được |
| 2 | Nền tảng | `users` (đăng nhập, PIN, chế độ riêng tư), `vault` (Entry, tag, thùng rác, kiểm trùng, FTS), Django admin | Test canary xanh; dùng được qua admin |
| 3 | Truyện và phim | `fiction`, `film`, export markdown | |
| 4 | Người và tài khoản | `people` + sổ follow, ô kiểm tra nhanh | |
| 5 | Đồng bộ và sao lưu | `sync`, backup, khôi phục | Chạy thật giữa hai máy |
| 6 | Tài chính | `finance` | |
| 7 | Các module còn lại | `feed`, `location`, `media`, `knowledge`, `collection`, import | |
| 8 | Reader và RAG | `reader`, `assistant`, bộ đánh giá RAG | |
| 9 | Giao diện | React UI, dashboard | |
| 10 | Mở rộng | `journal`, `music`, `shopping`, `software`, `vocabulary` | |

Mỗi phase được chia thành slice trong `docs/roadmap.md`.

---

## 15. Ràng buộc cứng

- Có cơ chế hoặc biện pháp đơn giản hơn thì dùng nó. Điều quan trọng là chức năng chạy được.
- Không overengineering, không làm project phình to không cần thiết.
- Không lặp lại vấn đề của repo cũ (`personal-private-vault`):
  - Không có banner trạng thái, tài liệu handoff, bộ đếm vòng review hay nhãn "FROZEN".
  - Trạng thái chỉ nằm trong `docs/PROGRESS.md`; lịch sử nằm trong git.
  - Mỗi sự thật chỉ ở một chỗ. `docs/` giữ khoảng 30 file trở xuống. ADR tối đa một trang.
- Không bao giờ ghi vào Ideaverse hay thư mục dữ liệu; không đưa dữ liệu thật vào repo.

---

## 16. Câu hỏi mở và rủi ro

| # | Câu hỏi hoặc rủi ro | Ảnh hưởng | Ai quyết / khi nào |
|:---:|:---|:---|:---|
| 1 | Cấu hình máy bàn (CPU, RAM, bản Windows, ổ trống) | Chọn model RAG | Xong 2026-12-21 (mục 3) |
| 2 | Nguồn RSS cụ thể | Feed | Tôi, ở phase 7 |
| 3 | LLM local thay đổi nhanh; Ollama đã có các dòng model mới mà Claude chưa kiểm chứng | Chất lượng RAG | Chọn bằng bộ đánh giá ở phase 8 |
| 4 | Chưa kiểm: `uuid.uuid7()` của Python 3.14, bản SQLite đi kèm, pyrage hỗ trợ passphrase, TypeScript 7 tương thích eslint | Chi tiết triển khai | Claude kiểm ở phase tương ứng |
| 5 | Logic đồng bộ là nơi dễ sinh lỗi nhất | Mất hoặc ghi đè dữ liệu | Test kịch bản bắt buộc; slice sync làm cẩn thận |
| 6 | Quên passphrase là mất bản sao lưu | Mất dữ liệu | Bỏ rủi ro này (2026-12-21): app tự giữ chìa khóa trên hai máy và trên Drive (`docs/plans/sync-safety.md`) |
| 7 | Model dễ bịa theo kiến thức Overlord có sẵn | Câu trả lời sai | Bắt buộc trích dẫn; chỉ trả lời từ nguồn |
| 8 | Plugin được bật ở cấp tài khoản claude.ai, không tắt riêng cho từng project được bằng công cụ của Claude | Tốn ngữ cảnh mỗi lượt | Tôi tự tắt trong app |

---

## 17. Thuật ngữ

Đã chuyển sang [glossary.md](glossary.md).

---

## 18. Tài liệu tham khảo

- Repo cũ (đã archive, private): https://github.com/vhvkhangg/personal-private-vault. Chỉ để rút bài học, không sao chép code.
  - Giữ ý tưởng: bảng `Entry` chung (ADR-0005), một người dùng (0006), sổ cái tài chính (0011), import có preview và kiểm trùng (0012), tìm kiếm ngay trong DB (0010), RAG trước UI.
  - Tránh: ID tự tăng, profile đăng nhập PUBLIC/PRIVATE (0029), JWT + refresh token, 3 ADR cho Google Drive, schema 90 bảng đóng băng sớm, 3 ngôn ngữ, quy trình handoff nặng.
- Vault Obsidian Ideaverse: https://github.com/vhvkhangg/Ideaverse (local: `%USERPROFILE%\Downloads\Ideaverse`)
- Harness: https://github.com/obra/superpowers · https://github.com/DietrichGebert/ponytail · https://github.com/affaan-m/ecc · https://github.com/upstash/context7
- Tài liệu Claude Code: https://code.claude.com/docs/en/memory.md · skills.md · sub-agents.md · hooks.md · permissions.md · settings.md
