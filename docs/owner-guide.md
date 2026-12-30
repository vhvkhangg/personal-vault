# Hướng dẫn dùng hằng ngày

Trang này viết cho anh (chủ app), bằng tiếng Việt, theo đúng những gì app làm hôm nay.
Mỗi khi một slice đổi cách dùng, trang này được sửa cùng lúc. Các lệnh dưới đây chạy
trong **PowerShell**, mở ở thư mục repo (`personal-vault`).
Muốn xem app làm được gì và giới hạn ở đâu: mở [tong-quan.html](tong-quan.html) bằng trình duyệt.

Hai chữ hay gặp:
- **Gói thay đổi**: mỗi lần đồng bộ, máy này gói những gì anh vừa sửa thành một tệp
  khóa bằng chìa khóa của app, bỏ vào thư mục `PV-Sync` trên Google Drive; máy kia đọc tệp đó.
- **Chìa khóa**: app tự tạo và tự giữ, dùng để khóa gói đồng bộ, bản sao lưu và ảnh. Anh
  không phải nhớ hay gõ gì; chỉ đừng xóa các file `PV-Chia-khoa…` trong thư mục đồng bộ.

## 1. Lần đầu trên một máy

Làm một lần cho laptop, một lần cho máy bàn.

1. Cài [uv](https://docs.astral.sh/uv/), Git và Google Drive for desktop. Trong thư mục
   repo chạy `uv sync`.
2. Tạo cơ sở dữ liệu và tài khoản đăng nhập (mật khẩu ít nhất 12 ký tự):
   ```powershell
   $env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py migrate; uv run python backend/manage.py createsuperuser
   ```
3. Mở app bằng `scripts\start.cmd`. Trình duyệt mở `http://127.0.0.1:8765/admin/`; đăng
   nhập. Muốn dùng phần NSFW thì bấm **Mở NSFW** ở đầu trang; lần đầu app mời đặt **PIN 6 số** (khác mật khẩu đăng nhập).
4. Vào **Đồng bộ → Máy này**, bấm **Bật đồng bộ**. App đã tự tìm thấy Google Drive và chọn
   sẵn thư mục, tên máy; không phải điền gì.

**Máy thứ hai**: đợi Google Drive tải xong thư mục `PersonalVault`, rồi làm lại 1–4.
Bắt đầu với cơ sở dữ liệu trống (đừng chép tệp dữ liệu từ máy kia sang): ở lần đồng bộ
đầu tiên, máy thứ hai tự nhận hết dữ liệu của máy thứ nhất.

## 2. Dùng hằng ngày

- **Mở app**: chạy `scripts\start.cmd`. Đăng nhập là dùng được mọi thứ bình thường, không cần PIN.
  Muốn xem hay thêm mục NSFW thì bấm **Mở NSFW** ở đầu trang rồi nhập PIN; bấm **Đóng NSFW** để giấu lại ngay, để yên 10 phút cũng tự đóng.
- **Ô số** (điểm, số chương, năm…): gõ `1000` hay `1.000` đều được. Gõ sai thì app báo ngay tại ô và giữ số cũ; muốn xóa số thì để trống ô rồi lưu.
- **Ô ngày**: bấm vào ô là lịch mở ra, chọn một ngày; nút **Hôm nay** ở ngay bên cạnh. Ngày cách đây nhiều năm thì gõ nhanh hơn: đóng lịch (phím Esc)
  rồi gõ ngày trước, tháng sau, ví dụ `29/12/2026`. Ghé gần nhất của địa điểm còn gõ được `12/2026` hoặc `2026`.
- **NSFW** là dấu duy nhất để giấu một mục. Đánh dấu được cho truyện, phim, người, tài khoản và bộ sưu tập; ảnh ẩn
  theo mục chứa nó. Mọi thứ khác, kể cả tài chính và người quen, hiện bình thường. Riêng tag mới tạo ở máy kia mà chưa mục
  thường nào dùng thì phải mở NSFW mới thấy.
- **Dòng trạng thái** ở đầu trang chủ admin và trang Máy này cho biết đồng bộ và sao lưu đang ra sao: xanh lá là không có việc gì phải làm,
  xanh dương là app đang tự lo, vàng là có việc cho anh, kèm nút để làm.
- **Đồng bộ tự chạy**: lúc mở app và mỗi 15 phút khi app đang mở. Muốn chạy ngay: admin →
  **Đồng bộ → Máy này → Đồng bộ ngay**.
- **Sao lưu tự chạy**: mỗi ngày một lần khi app đang mở, vào `PV-Backup` trên Drive. App
  giữ 14 bản theo ngày và 12 bản theo tháng. **Đồng bộ ngay** cũng làm luôn bản của hôm nay nếu chưa có. Muốn thêm một bản nữa: **Máy này → Sao lưu
  ngay**.
- **Tắt app**: đóng cửa sổ đen của `start.cmd` (hoặc bấm Ctrl+C trong đó).

### Ví và danh mục

- Vào **Tài chính → Ví → Thêm**. Tiền tệ mặc định là VND. Nhập số
  dư đầu như 1500000 hoặc -12.34, không dùng dấu ngăn hàng nghìn. Khi thêm ví, ngày
  bắt đầu để trống sẽ dùng hôm nay; khi sửa ví thì phải có ngày.
- Danh sách ví có bộ lọc loại ví, tiền tệ và trạng thái **Đã đóng**. Bộ lọc tiền tệ
  chỉ hiện loại tiền của các ví còn trong danh sách. Khi đổi tiền tệ, nhập lại số dư
  đầu nếu tiền tệ mới không chứa được phần lẻ hiện có.
- Vào **Tài chính → Danh mục** để quản lý cây Thu/Chi. Nếu muốn xóa một danh mục cha,
  hãy chuyển hoặc xóa những danh mục con được liệt kê trên trang xác nhận trước.
  Danh mục đang có giao dịch thì phải chuyển các giao dịch đó sang danh mục khác trước.

### Giao dịch

- Vào **Tài chính → Giao dịch → Thêm**. Chọn **Loại**: Chi (mặc định), Thu hoặc
  Chuyển tiền. Số tiền luôn là số dương, ví dụ `45000`; Loại cho biết tiền vào hay ra.
  Thu và Chi phải có danh mục (không biết chọn gì thì chọn **Khác**). Ngày để trống là
  hôm nay; không ghi được ngày sau hôm nay hay trước ngày bắt đầu của ví.
- **Chuyển tiền** giữa hai ví: chọn **Đến ví**. Hai ví cùng tiền tệ thì để trống **Số
  tiền nhận**; phí chuyển ghi thành một khoản Chi riêng. Hai ví khác tiền tệ (đổi 100
  USD sang ví VND) thì nhập số tiền ví nhận được, ví dụ `2540000`; app tự hiện tỷ giá
  "1 USD = 25 400 VND".
- Danh sách **Ví** hiện **Số dư** hôm nay (số dư đầu cộng các giao dịch). Bấm
  **Giao dịch** ở một ví để xem riêng giao dịch của ví đó; lọc theo tháng ở cột Ngày.
- Ví không dùng nữa: đánh dấu **Đã đóng**. Ví đã đóng không nhận, sửa hay xóa giao dịch.
  Ví đã có giao dịch thì không xóa được (số dư các ví khác sẽ sai).
- Tiền tệ của ví không đổi được sau khi thêm. Lỡ chọn sai: xóa ví (khi chưa có giao dịch)
  rồi thêm lại.
- Xóa một giao dịch là xóa hẳn, không vào thùng rác.

### Giao dịch có thể bị ghi hai lần

- Ở **Tài chính → Giao dịch**, nút **Có thể trùng (3)** cho biết có mấy nhóm cần xem. Mỗi nhóm là các giao dịch cùng ví, cùng
  số tiền, cùng là tiền ra hoặc cùng là tiền vào, cách nhau không quá 3 ngày. Cột **Nhập lúc** cho biết từng dòng được ghi khi nào.
- Ghi hai lần thật: bấm **Xóa** ở dòng thừa. Xóa xong app quay lại danh sách này.
- Đúng là hai lần khác nhau (cà phê mỗi sáng): bấm **Không trùng**, nhóm đó không hiện lại nữa. Bấm nhầm thì mở một giao
  dịch trong nhóm, bỏ chọn **Không trùng** rồi lưu.
- Chuyển tiền cũng được so: rút 2 triệu ghi một lần là Chuyển tiền, một lần là Chi từ cùng ví thì hiện thành một nhóm.
- Sửa loại, ví, số tiền hay ngày của một giao dịch thì dấu **Không trùng** của nó mất, app xem lại từ đầu.
- App chỉ liệt kê, không tự xóa hay gộp. Hai máy chưa đồng bộ mà mỗi máy xóa một dòng khác nhau của
  cùng một nhóm thì sau khi đồng bộ app báo xung đột để chọn giữ dòng nào.

### Đối chiếu ví với số dư thật

- Ở **Tài chính → Ví**, bấm **Đối chiếu** ở dòng của ví. Nhập **Số dư thực tế** ngân hàng đang hiện (hoặc tiền mặt đếm được) rồi
  bấm **Đối chiếu**. Thẻ tín dụng còn nợ 2 triệu thì nhập `-2000000`.
- **Khớp** thì xong: danh sách ví ghi "Khớp đến 25/12/2026", lần sau chỉ phải xem các giao dịch từ ngày đó.
- **Lệch** thì app cho biết lệch bao nhiêu, liệt kê các giao dịch kể từ lần khớp trước, và ở phần **Gợi ý** chỉ ra giao dịch nào
  có thể ghi thừa, ghi ngược chiều (Chi thành Thu) hay đang nằm ở ví khác. Gợi ý chỉ là khả năng, nhìn lại rồi hãy sửa.
- Quên ghi một khoản: bấm **Ghi khoản còn thiếu**. App điền sẵn ví, ngày và số tiền; chọn danh mục rồi lưu. Chưa bấm lưu thì
  chưa có gì được ghi. Khoản này tính vào báo cáo như mọi giao dịch.
- Sửa hay xóa xong app quay lại lần đối chiếu và tự tính lại, không phải nhập lại số dư.
- Nhập nhầm số dư: bấm **Xóa lần đối chiếu này** rồi nhập lại.
- Sau này sửa một giao dịch cũ thì cột **Đối chiếu** có thể đổi từ "Khớp" thành "Lệch". Đó là dấu hiệu nên xem lại.
- Dùng hai máy: đồng bộ cả hai trước khi đối chiếu, vì máy kia có thể còn giao dịch chưa gửi.

### Báo cáo thu chi

- Vào **Tài chính → Giao dịch → Báo cáo** (có cả nút ở danh sách Ví). Chọn **Kiểu**, điền ô hiện ra rồi bấm **Xem**. Mở lên là tháng này.
  - **Tuần**: chọn một ngày bất kỳ, app lấy cả tuần đó, từ thứ Hai đến Chủ nhật.
  - **Tháng**: chọn tháng.
  - **Nhiều tháng**: từ tháng nào đến tháng nào, tối đa 60 tháng.
  - **Năm**: gõ năm, ví dụ 2026.
- **Kỳ trước** và **Kỳ sau** chuyển sang tuần, tháng hay năm liền kề.
- Mỗi tiền tệ một khối riêng (VND trước), không cộng chung: **Tổng quan** (Thu, Chi, Chênh lệch), **Chi theo danh mục** và
  **Thu theo danh mục** (danh mục cha kèm phần trăm, danh mục con bên dưới; "Chung" là phần ghi thẳng vào danh mục cha), bảng
  **Ví** (Đầu kỳ · Thu · Chi · Chuyển vào · Chuyển ra · Cuối kỳ, để so với app ngân hàng).
- Bảng cuối để so sánh: 12 tuần gần đây, 12 tháng gần đây, hoặc từng tháng trong kỳ. Bấm một dòng để mở báo cáo của tuần hay tháng đó.
- Chuyển tiền giữa các ví của bạn không tính là Thu hay Chi. Bấm một danh mục hay một ví để xem đúng các giao dịch đó trong kỳ.

### Ngân sách

- Vào **Tài chính → Giao dịch → Ngân sách**. Gõ số tiền cho danh mục muốn giữ mức, ví dụ Ăn uống `3000000`, rồi bấm **Lưu**.
  Các tháng sau tự dùng lại số đó, không phải gõ lại. Để trống là không đặt ngân sách.
- Một tháng tiêu khác thường (Tết, đi chơi): mở tháng đó, gõ số mới, chọn **Chỉ tháng này** rồi lưu. Các tháng khác giữ nguyên.
- Đặt được cho tháng này và 12 tháng tới. Tháng cũ chỉ xem.
- Cột **Còn lại** cho biết còn bao nhiêu, sắp hết (đã chi từ 80%) hay đã vượt. Danh mục cha tính cả các danh mục con.
- Lưu một khoản Chi mà ngân sách sắp hết hay đã vượt thì app báo ngay dưới thông báo lưu. Danh mục đã vượt trong tháng hiện ở trang chủ.
- App chỉ báo, không chặn ghi giao dịch. Tiền còn dư cuối tháng không cộng sang tháng sau.

### Khoản lặp lại và Cần xem lại

- Tiền nhà, tiền điện, trả góp: vào **Tài chính → Giao dịch → Khoản lặp lại → Thêm**. Ghi tên, ví, số tiền, danh mục, lặp lại mỗi tháng (hoặc tuần, năm) và ngày đầu tiên.
  Số tiền mỗi lần một khác (tiền điện) thì để trống.
- App chỉ nhắc, không tự ghi. Tới ngày, trang chủ báo "1 khoản cần xem lại." Bấm vào đó rồi chọn:
  - **Ghi**: ghi thành giao dịch đúng ngày đến hạn. Ô số tiền trống thì gõ số vào trước.
  - **Sửa rồi ghi**: mở giao dịch đã điền sẵn để đổi ngày, ví hay ghi chú.
  - **Bỏ qua**: lần này không có.
- Khoản đó đã ghi tay rồi: app chỉ ra giao dịch giống vậy, bấm **Là giao dịch này** để không ghi hai lần.
- Lỡ bấm nhầm **Bỏ qua**, hoặc đã xóa giao dịch: mở khoản lặp lại, phần **Các lần đến hạn**, bấm **Nhắc lại**.
- Hết hẳn thì điền **Ngày cuối**, hoặc xóa khoản lặp lại. Giao dịch đã ghi vẫn còn.
- Ví đang dùng cho khoản lặp lại thì chưa xóa được: đổi ví ở khoản đó hoặc xóa khoản đó trước.

### Tự ghi từ thư MB và MoMo

App đọc thư báo giao dịch trong Gmail để bạn khỏi gõ tay. App chỉ đọc, không gửi, không xóa thư, và chỉ hỏi thư của ba địa chỉ gửi của MB và MoMo.

**Kết nối (một lần, trên một máy là đủ)**: vào **Tài chính → Giao dịch → Thư ngân hàng** và làm theo các bước ở đó. Xong thì:
- Bấm **Xem thử**: app cho xem nó hiểu 20 thư mới nhất thế nào, chưa lưu gì.
- Thấy đúng thì chọn **Đọc thư từ ngày** (xa nhất là 12 tháng trước) rồi bấm **Bắt đầu đọc**. Từ đó app tự đọc thư mới sau mỗi lần tự đồng bộ. Cần ngay thì bấm **Đọc thư ngay**.

**Hằng ngày**: trang chủ báo có thư chờ thì mở **Cần xem lại**, phần **Từ thư ngân hàng**.
- Chọn danh mục cho từng dòng rồi bấm **Ghi các dòng đã chọn**. Quán đã chọn danh mục một lần thì lần sau app tự ghi.
- Chuyển khoản cho người thì lần nào app cũng hỏi, trừ khi bạn chọn **Lần sau tự ghi**.
- Gặp số thẻ hay số tài khoản lạ, app hỏi đó là ví nào rồi nhớ luôn.
- Thư không phải khoản cần ghi thì bấm **Bỏ qua**. Lỡ tay thì vào **Thư ngân hàng**, bấm **Đưa lại**.
- Thư ghi "Không chắc do ngân hàng gửi": mở thư ra xem trước khi ghi. App không bao giờ tự ghi thư loại này.

**Khi app báo**:

| App báo | Bạn làm gì |
|:---|:---|
| Gmail cần kết nối lại | Thường do vừa đổi mật khẩu Google. Bấm **Kết nối lại**, không cần file |
| Chưa bật Gmail API | Bấm **Mở trang Gmail API**, bấm Enable, đợi vài phút rồi bấm **Xem thử** |
| File chìa khóa này không còn dùng được | Làm lại từ bước 1 ở trang đó |
| Đây là hộp thư khác | Bấm **Kết nối lại** và chọn đúng Gmail nhận thư ngân hàng |

**Thôi dùng**: bấm **Ngắt kết nối**. Các giao dịch đã ghi vẫn còn, máy kia vẫn đọc thư nếu đã kết nối.
Muốn thôi hẳn trên cả hai máy thì gỡ quyền của app ở trang tài khoản Google (có đường dẫn ngay dưới nút).

### Phim: danh sách tập

- Mở một phim, dòng **Tập** ở cuối trang cho biết từng mùa có bao nhiêu tập, ví dụ "Mùa 1: 12 tập".
- Đã xem hay chưa thì ghi ở **Trạng thái** của cả phim. Muốn nhớ ngày xem thì ghi vào **Nhận xét**.
- **Thêm tập** ở dòng đó: điền Mùa, Từ tập, Đến tập, ví dụ 1, 1 và 12. Tập đã có thì app bỏ qua.
- Bấm **Xem** rồi mở một tập để ghi tên, ghi chú hay tóm tắt. Có ghi chú thì tập tự được đánh dấu **Có đoạn hay** và
  hiện ngay dưới Nhận xét của phim.

### Truyện: tiến độ và các chương

- Điền **Số chương** (ví dụ 120) rồi lưu: ô **Tiến độ** thành danh sách để chọn. Đọc xong một chương thì bấm
  **Sang chương tiếp theo** ở cuối trang; nút này lưu luôn trang đang mở.
- Chưa biết số chương: gõ `15`, `15.5` hoặc `Ngoại truyện 2`.
- Mỗi quyển đếm lại từ chương 1: điền **Số chương từng quyển**, ví dụ `12, 10, 15`. App tự cộng ra Số chương.
- **Thêm chương** (ở dòng **Các chương**) khi muốn ghi tên, ghi chú hay tóm tắt cho một chương, hoặc cần chọn một
  chương lẻ như 15.5. Có ghi chú thì chương tự được đánh dấu **Có đoạn hay** và hiện ngay dưới Nhận xét.

### Truyện, phim: tóm tắt, ý tưởng và giai đoạn

- Trang của truyện và phim có ô **Tóm tắt** (cả câu chuyện, kể cả kết) và **Ý tưởng để học** (cách dựng thế giới,
  nhân vật, xung đột…). Ô **Nhận xét** vẫn để ghi ý kiến của anh.
- **Thêm giai đoạn** để ghi một sự kiện hay một chặng, ví dụ tên "Đại hội tông môn", Từ `40`, Đến `62`, kèm tóm tắt.
  Truyện chia quyển thì ghi `Quyển 3 chương 2` hay cả `Quyển 3`; phim thì ghi `Mùa 1 tập 4`. Không rõ thì để trống cả hai.
- Tìm kiếm ra được mọi chữ trong các ô này. Xóa một giai đoạn là mất hẳn, không vào Thùng rác.

### Truyện, phim: nhờ AI viết tóm tắt

- Trên trang của truyện hay phim, bấm **Tóm tắt bằng AI**. App không gửi gì đi đâu: anh tự chép sang AI rồi dán câu trả lời về.
- **Đưa cho AI**: app soạn sẵn đoạn chữ cho 20 chương đầu tiên chưa có tóm tắt. Muốn chọn khác thì sửa **Từ**, **Đến** rồi bấm
  **Cập nhật nội dung**. Bấm **Chép**, dán vào AI cùng với truyện. Chương dài khoảng 10.000 từ thì nên 10 chương một lần.
- **Nhập**: dán câu trả lời, bấm **Xem trước**. "Mới" là chưa có gì, "Thay" là sẽ đè lên chữ đang có (xem cột **Đang có**), "Giống" là
  không đổi. Bỏ tick dòng không muốn, rồi bấm **Nhập**. App tự đề nghị 20 chương kế tiếp.
- Đủ tóm tắt mọi chương thì app chọn sẵn **Cả truyện**, để AI viết tóm tắt toàn bộ, ý tưởng để học và các giai đoạn từ các tóm tắt đó.
  Truyện chưa ghi số chương thì anh tự chọn **Cả truyện**.
- Nhập không bao giờ xóa: mục nào AI bỏ trống thì app giữ nguyên. Chỗ nào AI ghi sai mẫu, app báo đúng dòng đó và chưa ghi gì.
- **Tải tóm tắt đang có** cho ra một file `.md` gồm mọi thứ đã ghi, sửa xong nhập lại được.

### Người: quan hệ với tôi

- Trang của mỗi người có ô **Quan hệ với tôi**, chọn một hoặc nhiều, ví dụ vừa **Bạn bè** vừa **Đồng nghiệp**. Không chọn gì thì là
  **Người lạ**, nên tác giả hay người nổi tiếng thì cứ để nguyên.
- **Mô tả quan hệ** để ghi rõ hơn, ví dụ "anh họ". Tick **Không còn liên lạc** khi hai người không còn liên lạc.
- Danh sách Người lọc được theo quan hệ và theo Không còn liên lạc.
- App không ghi quan hệ giữa hai người khác, ví dụ A là mẹ của B. Muốn nhớ thì viết vào **Ghi chú** của người đó.

### Ghi chú

- Vào **Ghi chú → Thêm**. Nhập **Tiêu đề** (bắt buộc, ví dụ "Cách pha cà phê phin") và
  **Nội dung** viết bằng markdown, ví dụ `## Dụng cụ` hay `- Phin nhôm`. Lưu xong,
  bấm **Xem trình bày** để đọc bản đã trình bày.
- Dùng được cú pháp Obsidian: `==tô sáng==`, `- [ ] việc cần làm`, `> [!note] khung ghi chú`, chú thích `[^1]`.
- **Liên kết**: gõ `[[Chọn hạt cà phê]]` để dẫn sang ghi chú đó, `[[Chọn hạt cà phê|chữ khác]]` để hiện chữ khác,
  `[[Chọn hạt cà phê#Rang]]` để tới đúng mục nhỏ. Chữ xám là chưa có ghi chú tên đó. Cuối trang có **Liên kết tới** và
  **Được nhắc tới trong**. Đổi tiêu đề thì liên kết không hỏng: app giữ tên cũ làm tên khác và báo cho bạn.
- **Chèn ảnh giữa bài**: lưu ghi chú trước, bấm **Thêm ảnh** ở mục **Ảnh** cuối trang, rồi bấm **Chép mã chèn** dưới ảnh và
  dán vào chỗ muốn ảnh hiện ra. Muốn chữ dưới ảnh khác đi thì sửa chữ trong ngoặc vuông của mã. Bấm vào ảnh ở **Xem trình
  bày** để mở ảnh gốc. Chỉ chèn được ảnh của chính ghi chú đó.
- Tick **Tag** để xếp nhóm ghi chú. Nhóm **Chủ đề** có sẵn nhưng còn trống: thêm tag
  như "Ẩm thực" ở **Dữ liệu chung → Tag** trước (app tự viết hoa chữ đầu mỗi từ: "Ẩm
  Thực"). Nhóm chỉ chọn một (như Kết thúc) chỉ nhận một tag.
- Tick **Yêu thích** cho ghi chú quan trọng: danh sách hiện ★. Ghi chú không có điểm.
- Danh sách xếp ghi chú vừa sửa lên đầu, có bộ lọc theo tag và yêu thích. Sửa tiêu đề
  ngay trong trang sửa; tìm kiếm thấy ghi chú theo tiêu đề mới và theo nội dung.
- Hai ghi chú trùng tiêu đề vẫn lưu được. Xóa ghi chú là bỏ vào thùng rác.

### Bộ sưu tập

- Vào **Bộ sưu tập → Thêm**. Nhập **Tên** (ví dụ "Top truyện cổ trang") và **Mô tả**
  nếu muốn. Tag và Yêu thích dùng như ở Ghi chú.
- Bảng **Các mục** ở cuối trang: chọn **Mục** ở dòng trống (truyện, phim, người, tài
  khoản, ví, ghi chú; hiện dạng "Tên (Loại)") và viết **Ghi chú** nếu muốn, tối đa
  1 000 ký tự. Mục phải có sẵn trong module của nó, ví dụ thêm truyện ở **Truyện →
  Thêm** trước. Cần thêm nhiều mục thì lưu rồi mở lại: mỗi lần có 3 dòng trống mới.
- Đổi thứ tự bằng cách gõ số vào **Thứ tự**: có A, B, C, D, gõ `2` cho D thì thành A, D,
  B, C. Để trống Thứ tự thì mục mới đứng cuối. Tick **Xóa** để bỏ mục khỏi bộ sưu tập
  (truyện hay phim đó vẫn còn).
- **Bộ tự đầy.** Lúc tạo, ở **Cách xếp mục** chọn **Tự đầy theo điều kiện** rồi chọn điều kiện. Ví dụ Loại Truyện, Có đủ các
  tag `HE`, Điểm từ `8`: truyện mới nào có HE và 9 điểm là tự vào bộ. Các điều kiện phải đúng cùng lúc.
  - Danh sách chỉ để xem, xếp theo Tên, Điểm cao trước hoặc Mới thêm trước. Muốn đổi thì sửa điều kiện, không thêm mục bằng tay.
  - Cách xếp mục không đổi được sau khi tạo.
  - Trang ghi "Không thấy một tag của điều kiện…" thì tag đó đã bị xóa, hoặc đang ẩn vì chưa mở NSFW.
- Một mục chỉ có một lần trong mỗi bộ sưu tập, nhưng có thể nằm trong nhiều bộ sưu tập.
  Bộ sưu tập không chứa bộ sưu tập khác. Trang của từng truyện, phim, địa điểm… có dòng **Nằm trong bộ sưu tập**,
  bấm vào tên để mở bộ sưu tập đó.
- Bộ sưu tập thường và NSFW tách riêng: bộ thường chỉ chứa mục thường, bộ NSFW chỉ chứa mục NSFW. Muốn tạo bộ
  NSFW thì bấm **Mở NSFW**, thêm bộ sưu tập và tick **NSFW**. Đổi dấu NSFW của một mục thì app tự lấy nó ra khỏi bộ
  sưu tập khác loại và báo cho bạn. Mục bỏ vào thùng rác cũng biến khỏi bộ sưu tập; khôi phục thì nó trở lại gần chỗ
  cũ. Bộ sưu tập không có điểm, dùng ★ Yêu thích.

### Ảnh

- Vào **Ảnh → Thêm**. Chọn **Mục** (ví dụ "Truyện A (Truyện)") và một hoặc nhiều tệp
  ảnh: JPG, PNG, WebP hoặc GIF, mỗi ảnh tối đa 30 MB, mỗi lần tối đa 10 ảnh và 200 MB.
  Ảnh HEIC của iPhone: đổi sang JPG trước. Một tệp lỗi thì cả lần thêm không lưu gì,
  form báo tên tệp và lý do.
- Ảnh đầu tiên của một mục tự thành **Ảnh chính** (poster, ảnh đại diện). Muốn đổi: mở
  ảnh khác, tick Ảnh chính, lưu. Danh sách Ảnh hiện ảnh nhỏ, mục, chú thích, kích thước, ngày thêm.
- **Chú thích** là dòng chữ ngắn dưới ảnh, ví dụ `Bàn cạnh cửa sổ`. Ghi lúc thêm thì dùng cho
  mọi ảnh lần đó; mở từng ảnh để sửa riêng.
- Mục là NSFW hay vào thùng rác thì mọi ảnh của nó cũng ẩn theo.
- Mọi ảnh được khóa trong `PV-Media` trên Drive: mở bằng Explorer hay
  Drive web chỉ thấy tệp `.age`. Đừng tự xóa tệp trong đó: xóa ảnh trong app là đủ.
- Xóa ảnh là bỏ vào **Thùng rác**, khôi phục được. Thêm lại đúng ảnh đang ở Thùng rác thì app nhắc khôi phục nó.
- "Ảnh chưa tải về máy này…" ở máy kia: chờ Google Drive tải xong, ảnh tự hiện.
- **Kiểm tra ảnh** (nút trên danh sách Ảnh): cho biết tệp ảnh nào thiếu hay hỏng, ở máy này hay trên Google Drive, và việc cần làm.
  Mở ra là có kết quả ngay, xem theo tên và cỡ tệp. **Kiểm tra kỹ** mở thử từng ảnh trên máy này, chạy ngầm nên cứ làm việc khác.
  **Sửa những ảnh sửa được** chép lại từ bản còn tốt; không xóa tệp nào. "Chưa có trên máy này" là bình thường ở máy mới: app tự tải dần.
  Không máy nào còn bản tốt thì xóa ảnh, xóa hẳn nó trong Thùng rác, rồi thêm lại.

### Địa điểm

- Vào **Địa điểm → Thêm**. Nhập **Tên** (ví dụ "Phở Gió"), chọn **Loại** (Quán ăn, Quán
  nước cho cà phê, trà sữa, quán bar…) và **Trạng thái**: Muốn đến hoặc Đã đến.
- **Ghé gần nhất**: ngày ghé lần gần nhất, nhớ tới đâu ghi tới đó: `20/12/2026`, `12/2026` hoặc `2026`. Lần sau ghé lại
  thì sửa ngày đè lên; app chỉ giữ lần gần nhất. Điền hay đổi ngày thì trạng thái tự thành Đã đến.
- Địa chỉ có ba ô: **Số nhà, đường** gõ tự do (ví dụ `12 Hoa Sữa`); **Phường/xã** gõ vài
  chữ rồi chọn (ví dụ gõ `bến thành`); **Tỉnh/thành** để trống thì app tự điền theo
  phường. Chưa biết phường thì chỉ chọn Tỉnh/thành. Danh sách theo đơn vị hành chính từ
  01/07/2025, không còn quận/huyện. Đổi sang phường ở tỉnh khác thì tỉnh/thành tự đổi
  theo.
- Địa điểm ở nước ngoài: chọn **Quốc gia**, ghi cả địa chỉ vào ô Số nhà, đường, để trống
  Phường/xã và Tỉnh/thành.
- **Tọa độ**: trên Google Maps, nhấn giữ (hoặc chuột phải) vào điểm rồi chép dòng số,
  dán vào, ví dụ `10.772300, 106.698000`. Dán cả link dài của Google Maps cũng được; link rút gọn thì không. Có tọa độ thì có link **Mở trên Google Maps**.
  Lưu ý: bấm link thì tọa độ nằm lại trong lịch sử trình duyệt, và bấm Đóng NSFW
  không che tab Google Maps; với nhà riêng, nhà người thân nên mở ở cửa sổ ẩn danh. Bài báo mở từ Nguồn tin cũng vậy.
- **Có gì gần đây** (trên trang của địa điểm): những chỗ khác bạn đã lưu trong vòng 1 đến 30 km, gần nhất trước, theo
  đường chim bay; bên dưới là những chỗ cùng phường/xã chưa có tọa độ. Muốn xem quanh một điểm bất kỳ: ở danh sách
  Địa điểm bấm **Gần một chỗ** rồi dán tọa độ. App tự tính trên máy, không gửi gì ra ngoài.
- **Giá**: một giá hoặc hai giá thấp nhất, cao nhất, ví dụ `45.000`, `50.000 - 80.000`, `50k-80k`; `0` là
  Miễn phí. Tiền tệ chọn sẵn VND. Danh sách có cột Giá và bộ lọc theo khoảng giá (chỉ giá VND, theo giá thấp nhất).
- **Điểm** từ 1 đến 10, **Nhận xét** ghi món nên gọi, giờ mở cửa… Tag và Yêu thích
  dùng như ở Ghi chú. Mục **Ảnh** ở cuối trang có link **Thêm ảnh**, mở sẵn
  trang Ảnh → Thêm cho đúng địa điểm này; thêm xong thì quay lại trang địa điểm.
- Danh sách lọc được theo loại, trạng thái, tỉnh/thành, quốc gia, tag và yêu thích. Các
  trang **Tỉnh/thành** và **Phường/xã** chỉ để xem. Khi có phường bị sáp nhập, địa điểm
  cũ vẫn giữ và hiện "(đã sáp nhập)"; chọn phường mới rồi lưu là xong.

### Nguồn tin

- Vào **Nguồn tin → Nguồn tin → Thêm**. Nhập **Tên** (ví dụ "VnExpress – Mới nhất") và
  **Địa chỉ RSS**, là địa chỉ của RSS chứ không phải trang chủ (ví dụ
  `https://vnexpress.net/rss/tin-moi-nhat.rss`). Trên trang web, tìm biểu tượng RSS hoặc
  link có chữ rss, feed, atom. Lưu xong app tải bài ngay và báo số bài mới.
- **Bài mới**: bài chưa đọc của mọi nguồn, mới nhất ở trên. Bấm tiêu đề để mở bài trên trang gốc
  (tab mới); bài đó có dấu ✓ ở cột **Đã đọc** và lần sau mở trang sẽ không còn. Xem lại: bộ lọc **đã đọc** → Đã đọc hoặc Tất cả.
  Đánh dấu cả danh sách đang lọc: **Đánh dấu tất cả đã đọc**; vài bài: tick rồi chọn **Đánh dấu đã đọc** hay **Đánh dấu chưa đọc**. Lọc theo nguồn hoặc ngày đăng; ô tìm kiếm tìm chữ trong tiêu đề và tóm tắt.
  Muốn xem bài mới thì bấm **Lấy bài mới từ mọi nguồn** (vài giây, trang chậm có thể tới
  20 giây). Mỗi máy tự tải danh sách này và nhớ riêng bài đã đọc, không đồng bộ.
- Cột **Ảnh** ở Bài mới lấy thẳng từ trang báo, cần có mạng; trang nào không cho hoặc không có ảnh thì để trống. Khi **Lưu bài**, app tải ảnh về giữ luôn;
  ảnh không đúng thì mở bài đã lưu để thêm ảnh khác hoặc xóa.
- Muốn giữ bài: tick bài rồi chọn **Lưu bài**. Bài sang **Bài đã lưu**: gắn tag, Yêu
  thích, tìm kiếm và export được, đồng bộ sang máy kia. Bài đọc ở nơi khác cũng thêm tay
  được ở Bài đã lưu → Thêm.
- App tự bỏ **đuôi theo dõi** của link (như `?utm_source=…` hay `#vn_source=…` của VnExpress), nên
  cùng một bài lấy từ hai nguồn hoặc bạn dán tay vẫn được nhận ra và có dấu ✓.
- Báo sửa tiêu đề thì bài chưa lưu đổi theo ở lần lấy sau, vẫn đứng chỗ cũ và không tính là bài
  mới. Bài đã có ✓ giữ nguyên như lúc bạn lưu.
- Bài chưa lưu tự biến mất khoảng 30 ngày sau khi trang bỏ nó khỏi RSS. Bài đã lưu thì
  giữ mãi.
- Đổi địa chỉ RSS của một nguồn thì bài chưa lưu của địa chỉ cũ ẩn ngay và mất ở lần lấy
  bài sau: muốn giữ bài nào thì lưu trước khi đổi.
- Cột **Kết quả** ở Nguồn tin cho biết lần lấy gần nhất. "Trang từ chối…" nghĩa là trang
  không cho app đọc: tìm địa chỉ RSS khác của trang hoặc bỏ nguồn đó.

### Thùng rác

- Xóa truyện, phim, người, tài khoản, địa điểm, ghi chú, bộ sưu tập, ví, nguồn tin, bài đã lưu hay một ảnh thì mục đó vào **Thùng rác**, chưa mất.
  Trang chủ có link **Thùng rác**; mục vừa xóa nằm trên cùng.
- **Khôi phục**: mục trở lại với đủ mọi thứ nó có. **Xóa hẳn**: mất luôn, không lấy lại được; app hỏi lại trước khi xóa.
- Xóa hẳn thì ảnh cũng mất trên Google Drive và hai máy, app tự làm: trên Drive và máy kia là khi máy kia đồng bộ lần tới, ở máy vừa xóa là sau 30 ngày
  (chờ như vậy để ảnh không mất khi máy kia chọn giữ lại mục đó). Máy kia không đồng bộ thì tệp trên Drive cũng mất sau 30 ngày.
- **Dọn thùng rác**: xóa hẳn mọi mục trang đang liệt kê; app nói rõ bao nhiêu mục rồi mới hỏi. Đang lọc một loại thì không
  có nút này, chọn lại "Tất cả" là có.
- Thùng rác không tự dọn. Giao dịch, chương, tập và giai đoạn không vào thùng rác: xóa là mất hẳn.

### Xuất ra file

Trang chủ admin → hộp **Xuất / nhập dữ liệu** → **Tải về (không có mục NSFW)** ở dòng cần xuất. Khi đã bấm **Mở NSFW** và nhập
PIN, các dòng Truyện, Phim, Người, Tài khoản, Bộ sưu tập có thêm link thứ hai, ví dụ **Truyện (NSFW)**: file đó chỉ gồm mục NSFW.

### Nhập Truyện, Phim, Ghi chú, Địa điểm từ file

Dùng khi có cả danh sách cần thêm một lần, thay vì gõ từng mục.
- Trang chủ admin → hộp **Xuất / nhập dữ liệu** → dòng Truyện (hoặc Phim, Ghi chú, Địa điểm) →
  **Nhập từ file**. Trang này liệt kê các cột (chỉ **Tên** là bắt buộc) và có một ví dụ JSON.
- **Nhờ AI làm file**: chép danh sách truyện trên một trang web vào khung chat AI, dán
  kèm bảng cột và ví dụ JSON trên trang, rồi nhờ "làm JSON theo các cột này". Lưu câu
  trả lời thành tệp `truyen.json`.
- **Dùng bảng tính**: bấm **Tải file mẫu CSV**, điền trong Google Sheets hoặc Excel. Với
  Excel, khi lưu chọn **CSV UTF-8 (Comma delimited)**; kiểu "CSV" thường sẽ bị từ chối.
  Excel tiếng Việt có thể mở file mẫu thành một cột duy nhất: lúc đó vào **Data → From
  Text/CSV** để mở, hoặc dùng Google Sheets.
- Chọn file → **Xem trước**. Mỗi dòng có một tình trạng: **Mới**, **Đã có** (tên trùng
  một mục sẵn có, kèm link tới mục đó), **Có thể trùng** (tên gần giống) hoặc **Lỗi**
  (ghi rõ lỗi gì). Dòng Mới và Có thể trùng được tick sẵn, dòng Đã có thì không; tick
  lại tùy ý rồi bấm **Nhập**.
- Chỉ cần một dòng lỗi là chưa dòng nào được ghi: sửa file rồi tải lên lại. Tag phải có
  sẵn (tạo ở **Dữ liệu chung → Tag**). Tác giả, đạo diễn hay diễn viên chưa có thì app
  tự tạo **Người sáng tác** mới. Ghi vai trò trong ngoặc, ví dụ "Mộc Lan (Họa sĩ)" hoặc
  "Lê Hà (vai Tiểu Vân)".
- Sau khi bấm Xem trước, file chờ 30 phút. Nhập chỉ thêm mục mới, không bao giờ sửa mục
  đang có. Mỗi file tối đa 2 MB và 1.000 dòng.
- **Nhập ghi chú Obsidian (file `.md`)**: ở ô chọn file, mở thư mục ghi chú, Ctrl+A rồi
  Open; mỗi file là một mục, tối đa 1.000 file và 2 MB mỗi lần. Phần đầu file (giữa hai
  dòng `---`) ghi `Cột: giá trị`, ví dụ `Tác giả: Lâm Vân`, `tags: [Cổ Trang]`. Tên lấy
  từ cột Tên, nếu không có thì từ dòng `# Tiêu đề` đầu tiên, nếu không nữa thì từ tên
  file. Phần thân thành Nhận xét (truyện, phim) hoặc Nội dung (ghi chú).
- Dòng nào app không biết (ví dụ `bìa:`, `ngày đọc:`) vẫn được giữ nguyên: với truyện và
  phim nằm cuối Nhận xét dưới dòng "Thông tin khác từ file:", với ghi chú nằm ở đầu Nội
  dung. Nếu phần đầu file viết sai (thiếu dấu `:`), dòng của file đó báo "lỗi cú pháp ở
  dòng …": mở file trong Obsidian, sửa đúng dòng đó rồi tải lên lại.

### Vault Obsidian (Ideaverse)

App đọc thư mục Ideaverse trên máy này và không bao giờ ghi vào đó. Đường dẫn lấy từ
`IDEAVERSE_PATH` trong `.env` (mặc định `Downloads\Ideaverse`).
- Vào **Vault Obsidian → Trang** → bấm **Quét lại Ideaverse**. Vài giây sau app báo, ví
  dụ: "Ideaverse: 248 trang (248 mới, 0 đổi, 0 bỏ đi). 12 liên kết hỏng, 2 trang có vấn
  đề." Mỗi lần sửa vault trong Obsidian xong thì bấm quét lại; mỗi máy tự quét, không
  đồng bộ.
- Bấm **Đọc Ideaverse** ở danh sách Trang để mở cây thư mục. Chọn trang, bấm một mục
  trong **Mục lục** để nhảy đến heading, hoặc xem **Liên kết tới trang này**. Đưa chuột
  lên liên kết trong bài để xem trước. Bấm **Quét lại Ideaverse** ngay trên màn hình
  đọc để cập nhật và quay lại trang đang mở.
- Trang đọc hiện như trong Obsidian: chữ tô sáng `==chữ==`, việc cần làm `- [ ]` thành ☐ và `- [x]` thành ☑ (chỉ để
  xem), chú thích `[^1]` thành số nhỏ, bấm để xuống cuối trang và quay lại.
- Danh sách hiện mọi file `.md` (trừ thư mục bắt đầu bằng dấu chấm như `.obsidian`), theo
  thứ tự thư mục như trong Obsidian, tối đa 500 trang một lần. Danh sách này không có ô
  tìm kiếm (dùng Ctrl+F); để tìm nội dung, dùng **Tìm trong vault** ở màn hình đọc (bên
  dưới). Bộ lọc **Vấn đề → Có** hiện các trang lỗi (frontmatter viết sai, file không
  phải UTF-8, file lớn hơn 2 MB…).
- Bấm tên trang để xem đường dẫn, frontmatter, các heading, liên kết ra và các trang trỏ
  tới nó.
- **Vault Obsidian → Liên kết** mở sẵn các liên kết **Hỏng**: trỏ tới trang không có,
  hoặc trang có nhưng heading không có (thường do đổi tên heading). Mở Obsidian, sửa ở
  đúng trang và dòng ghi trong bảng, rồi quét lại. Lọc **Nhiều trang cùng tên** để thấy
  liên kết `[[Tên]]` mà vault có nhiều file trùng tên; nên ghi rõ thư mục.
- Phần trong `%% … %%` được coi là ghi chú ẩn: liên kết trong đó không tính.
- Báo "Không thấy thư mục Ideaverse": sửa `IDEAVERSE_PATH` trong `.env` rồi khởi động
  lại app. Chỉ mục cũ vẫn giữ nguyên.

#### Tìm trong vault
- Cần Ollama cho phần tìm theo nghĩa (làm một lần mỗi máy): cài Ollama
  (https://ollama.com hoặc `winget install Ollama.Ollama`), rồi mở PowerShell chạy
  `ollama pull bge-m3` (tải khoảng 1,2 GB). Ollama chạy nền khi bật máy. Không có Ollama
  thì vẫn tìm được theo từ.
- Ở màn hình đọc, gõ vào ô **Tìm trong vault** phía trên cây thư mục, bấm **Tìm**. Kết
  quả gồm trang vault và truyện, phim, địa điểm của anh, kèm đoạn khớp nhất và một đoạn
  trích. Bấm vào trang là mở đúng heading đó; bấm vào truyện, phim, địa điểm là mở trang
  sửa của mục đó. Tìm có phân biệt dấu: `linh van` không ra `Linh văn`. Tìm theo nghĩa
  cũng ra kết quả không chứa đúng chữ đã gõ, ví dụ `người dạy Lam Phong` ra mục "Sư phụ",
  `truyện trọng sinh trả thù` ra truyện có Nhận xét "trọng sinh … báo thù".
- Truyện, phim, địa điểm được tìm theo tên, tên khác, tag, các thông tin như định dạng,
  quốc gia, trạng thái, địa chỉ, và Nhận xét. Tên tác giả, diễn viên không tính: gõ tên
  tác giả sẽ không ra truyện của họ.
- Ô **Tìm trong** chọn chỉ tìm ở **Trang vault**, **Truyện**, **Phim** hoặc **Địa điểm**;
  mặc định là **Tất cả**.
- Sửa hay bỏ vào thùng rác một mục (ở máy này hay nhận qua đồng bộ) thì kết quả tìm đổi
  theo ngay. Mục đánh dấu NSFW không bao giờ hiện ở đây và trợ lý không đọc nó, kể cả khi
  đã nhập PIN; bỏ dấu thì tìm lại được.
- **Sau lần cập nhật app có tính năng này, bấm Cập nhật chỉ mục một lần** (ở trang kết
  quả tìm) để đưa truyện, phim, địa điểm đã có vào chỉ mục; mục thêm hoặc sửa sau đó tự
  vào. Cũng bấm nút này khi truyện, phim, địa điểm không tìm thấy được, ví dụ sau khi
  khôi phục bản sao lưu cũ. Khoảng 5 giây cho mỗi 1.000 mục (ước tính từ lần đo thử).
- Trang kết quả hiện "Chỉ mục: … đoạn từ … trang vault và … truyện, phim, địa điểm" và
  "Vector: … / … đoạn". Sau mỗi lần
  **Quét lại Ideaverse**, phần mới sửa tìm theo từ được ngay; vector tự tính ở nền (lần
  đầu trên laptop khoảng 13 phút, các lần sau chỉ tính phần đã sửa). Tải lại trang để
  xem tiến độ.
- Thấy "Chỉ tìm theo từ: …": làm theo lời nhắc trong câu đó (mở Ollama, hoặc chạy
  `ollama pull bge-m3`), rồi bấm **Tính vector** để tính lại. Nếu báo "Lần tính vector
  gần nhất lỗi: …", sửa theo lời nhắc rồi bấm **Tính vector**.
- Chỉ mục là của riêng từng máy, không đồng bộ: mỗi máy tự quét và tự tính vector.

#### Tra cứu trang
- Ở màn hình đọc, mở một trang (ví dụ một nhân vật) rồi bấm **Tra cứu trang này** ở cột
  phải. Không cần Ollama.
- **Xuất hiện lần đầu trong Cốt Truyện**: chương có số nhỏ nhất có liên kết tới trang này,
  hoặc nhắc tên trang hay một tên trong `aliases` của nó; bấm vào là mở đúng heading.
  Dòng lý do ("Có liên kết tới trang này" hoặc "Nhắc tên “…”") giúp kiểm tra; alias quá
  ngắn như `Lam` có thể khớp nhầm, khi đó nên đổi alias trong Obsidian.
- Một chương là một trang trong `CORE/Cốt Truyện` (cả thư mục con) có thuộc tính
  `chapter` là số, ví dụ `chapter: 3` hoặc `chapter: 2.5`. Trang trong đó có `chapter`
  không phải số (`chapter: Ngoại truyện`) được liệt kê ở cuối để sửa. Bản nháp ở
  `SANDBOX` không tính.
- Tên được so nguyên cụm, không phân biệt hoa thường và dấu câu, nhưng phân biệt dấu
  tiếng Việt: `Lam Phong` khớp "lam phong," nhưng không khớp "Lâm Phong".
- **Có trong … chương** liệt kê mọi chương có trang này. **Trang liên quan (một bước)**
  là các trang nó liên kết tới và các trang liên kết về nó.
- Sau khi viết hoặc sửa chương trong Obsidian, bấm **Quét lại Ideaverse** rồi tra cứu lại.

#### Hỏi trợ lý
- Cần thêm model viết câu trả lời (một lần mỗi máy; laptop đã có): mở PowerShell chạy
  `ollama pull qwen3.5:4b` (tải khoảng 3,3 GB). Mọi thứ chạy trên máy, không gửi đi đâu.
  Máy bàn có card đồ họa nên dùng model lớn hơn, `qwen3.5:9b` (6,6 GB, đã tải sẵn): thêm
  dòng `PV_ANSWER_MODEL=qwen3.5:9b` vào tệp `.env` ở thư mục repo (chưa có thì chép từ
  `.env.example`) rồi mở lại app. Câu đầu
  tiên chờ nạp model khoảng 2 phút, các câu sau thường dưới 10 giây.
- Ở trang kết quả tìm, bấm **Hỏi trợ lý**; gõ câu hỏi (tối đa 500 ký tự), chọn **Hỏi về**
  (mặc định Tất cả) rồi bấm **Hỏi**. Trang hiện bước đang làm, thời gian đã chạy và chữ
  hiện dần. Trên laptop một câu có thể mất vài phút (lần đầu nạp model lâu hơn); tự
  dừng sau 15 phút. Bấm **Dừng** để ngừng sớm: phần đã viết vẫn giữ.
- Mỗi ý có số nguồn như `[1]`; bấm vào là mở đúng heading của trang (hoặc trang sửa của
  truyện, phim, địa điểm). Danh sách **Nguồn** bên dưới là mọi đoạn trợ lý đã đọc, đoạn
  không được trích ghi "(không trích)". Trợ lý chỉ trả lời từ nguồn; không có thì nó viết
  "Không tìm thấy trong nguồn."
- **Giới hạn nguồn** (không bắt buộc), nằm dưới ô câu hỏi:
  - **Chỉ canon**: bỏ qua trang trong `IDEAS/` và `SANDBOX/`; truyện, phim, địa điểm vẫn được đọc.
  - **Phải có từ**, ví dụ `linh văn, Bạch Lão`: chỉ đọc trang, truyện, phim, địa điểm có đủ các từ đó.
  - **Không được có từ**, ví dụ `ngược`: bỏ qua cả trang hoặc cả truyện có một trong các từ đó, kể cả khi từ chỉ
    nằm trong tag.
  - Các từ ngăn cách bằng dấu phẩy và phải gõ đúng dấu (`linh van` không khớp `linh văn`). Khi hỏi về một trang thì chỉ
    có **Chỉ canon**.
- Bấm **Sửa câu hỏi này** dưới câu trả lời để mở lại câu hỏi cùng các giới hạn, sửa một chỗ rồi hỏi lại.
- Trợ lý đọc trang trong `CORE/`; trang trong `IDEAS/` và `SANDBOX/` cũng đọc nhưng gắn
  "chưa canon". Không đọc `REFERENCE/`, `DOCS/`, `TEMPLATES/` và trang ở gốc vault.
- Hỏi về một trang: mở trang (ví dụ một nhân vật) → **Hỏi về trang này**, rồi hỏi "Cho
  tôi thông tin của nhân vật này". Trợ lý biết đang hỏi trang nào, đọc trang đó, chương nó
  xuất hiện lần đầu và các trang liên kết một bước. Câu trả lời trên laptop thường ngắn.
- Muốn biết nhân vật xuất hiện lần đầu ở chương nào, xem **Tra cứu trang này** (luôn
  đúng); model nhỏ trên laptop hay trả lời "Không tìm thấy trong nguồn." cho câu này.
- Câu hỏi có tên tag (ví dụ `Tìm 1 bộ truyện HE, 1v1, cổ trang`) chỉ đọc truyện, phim, địa
  điểm có đủ các tag đó, và ghi rõ "Chỉ dùng … có đủ tag: …". Muốn bỏ trang vault ra, chọn
  **Hỏi về: Truyện**.
- Mỗi lúc chỉ trả lời một câu. **Câu hỏi gần đây** giữ 20 câu cuối đến khi tắt
  app. Câu trả lời có nguồn vừa đổi (sửa, đánh dấu NSFW, bỏ thùng rác) sẽ ẩn đi; hỏi lại để có câu trả lời mới.
- Báo lỗi Ollama: làm theo lời nhắc (mở Ollama, hoặc chạy `ollama pull qwen3.5:4b`) rồi hỏi
  lại; các nguồn tìm được vẫn hiện để mở.

## 3. Dùng hai máy: thói quen nên giữ

Ví dụ: sáng anh thêm 3 truyện trên laptop, tối mở máy bàn.

1. Trên laptop, trước khi gập máy: **Đồng bộ ngay**, rồi đợi biểu tượng Google Drive báo
   đã tải lên xong.
2. Trên máy bàn: bật máy, đợi Google Drive tải xong, rồi mới mở app. App tự đồng bộ khi
   mở; 3 truyện hiện ra.

Hai máy cùng thêm ảnh đầu tiên cho một mục trước khi đồng bộ thì mỗi máy báo một xung
đột "trùng với một bản ghi ở máy này": ở một máy, bỏ tick Ảnh chính của ảnh mình (hoặc
xóa bớt một bản nếu là cùng một ảnh, rồi xóa hẳn nó trong Thùng rác); lần đồng bộ sau cả hai máy tự khớp.

Quên bước 1 cũng không mất gì: những thay đổi đó nằm chờ trên laptop và sang máy bàn ở
lần laptop đồng bộ tiếp theo. Chỉ là máy bàn chưa thấy chúng ngay.

## 4. Khi có xung đột

Ví dụ: anh sửa điểm của cùng một truyện trên laptop (8) và trên máy bàn (9) trước khi
hai máy kịp đồng bộ. App không tự chọn hộ anh.

1. Admin → **Đồng bộ → Xung đột**: mở dòng đó, app hiện hai bản cạnh nhau.
2. Mỗi chỗ khác nhau đã chọn sẵn bản của máy đang dùng. Đổi chỗ anh muốn rồi bấm **Lưu lựa chọn**, ví dụ
   lấy điểm bên này, nhận xét bên kia. Muốn lấy nguyên một bản thì bấm **Giữ bản máy này** hoặc
   **Lấy bản máy kia**. Lựa chọn có hiệu lực ngay ở máy này; lần đồng bộ tới, máy kia tự đóng xung đột của nó.
   Trong lúc chờ anh chọn, bản ở máy này giữ nguyên.
3. Nếu lựa chọn đó xóa hẳn một bản ghi, app hỏi lại một lần, vì xóa là xóa trên cả hai
   máy.

## 5. Khi trang "Máy này" báo vấn đề

| App báo | Nghĩa là | Anh làm gì |
|:---|:---|:---|
| thiếu gói (kèm số gói) | Drive chưa tải tệp đó về | Đợi Drive xong, bấm **Đồng bộ ngay** |
| thiếu chìa khóa | Drive chưa tải file `PV-Chia-khoa…` về | Đợi Drive xong; nếu vẫn vậy, chép các file `PV-Chia-khoa…` từ máy kia vào thư mục đồng bộ |
| app mới hơn | Máy kia chạy bản app mới hơn | Cập nhật máy này (`git pull`, `uv sync`), mở lại app |
| Nút **"Gói N đã mất hẳn: nhờ máy kia gửi lại"** | Tệp đó bị xóa hay hỏng trên Drive | Chỉ bấm khi chắc chắn Drive không còn tệp đó. Máy kia gửi lại ở lần đồng bộ tới |

## 6. Khôi phục từ bản sao lưu

**Máy này → Khôi phục từ bản sao lưu**. Trên máy mới, hoặc khi file dữ liệu bị mất hay hỏng, trang đó tự mở
khi anh chạy `scripts\start.cmd`. Trang tự chỉ từng bước.

**Thay một máy đã hỏng**: làm bước 1 của phần 1, đợi Google Drive tải xong, bỏ qua bước 2 và chạy luôn
`scripts\start.cmd`. Chọn bản của máy nào thì máy này trở thành máy đó, nên chỉ chọn máy đã hỏng hoặc không dùng nữa.

**Muốn quay lại dữ liệu trước lúc khôi phục**: tắt app; trong thư mục dữ liệu (`%LOCALAPPDATA%\PersonalVault`) chuyển
`vault.sqlite3` (cùng `vault.sqlite3-journal`, `vault.sqlite3-wal`, `vault.sqlite3-shm` nếu có) ra chỗ khác, rồi đổi tên
`vault.sqlite3.before-restore-<thời-điểm>` thành `vault.sqlite3` (và các tệp `-journal`, `-wal`, `-shm` đi kèm nếu
có). Mở app lại.

**Nếu trang khôi phục không mở được**: tắt app, chạy `scripts\restore.cmd --list` để xem các bản sao lưu, rồi
`scripts\restore.cmd <tên-tệp>`.

**Diễn tập** mỗi phase lớn một lần: **Sao lưu ngay**, khôi phục bản vừa tạo, rồi xem thử một mục anh nhớ chắc.

### Xem bản cũ của một mục

Lỡ sửa hay xóa nhầm một mục thì không cần khôi phục cả app. Cần PIN:
- **Lỡ sửa**: mở mục đó, bấm **Bản cũ**, chọn một ngày. Trang đặt nội dung ngày đó cạnh nội dung bây giờ, chỗ khác nhau được tô màu và chọn sẵn bản cũ.
  Chỗ nào muốn giữ như đang có thì chọn **Bây giờ**, rồi bấm **Lấy lại**. Ví dụ: lấy lại nhận xét cũ mà vẫn giữ các tag vừa thêm.
- **Lỡ bỏ vào thùng rác**: làm y như vậy, **Lấy lại** đưa mục đó ra khỏi thùng rác. Mục đã xóa hẳn thì chỉ xem được, muốn dùng lại thì chép sang một mục mới.
- Dấu NSFW luôn giữ như bây giờ. Mục khi đó là NSFW mà bây giờ không thì trang nhắc đánh dấu NSFW trước.
- **Không thấy một mục đâu**: **Máy này → Xem bản cũ**, chọn một ngày. Danh sách cho biết mục nào đã mất, đang ở thùng rác hay đã đổi
  so với hôm đó; bấm **Xem** để đọc lại nội dung.

Máy nào xem bản sao lưu của máy đó. Mở một bản mất vài giây.

## 7. Quên mật khẩu, PIN

- **Quên PIN**: tắt app, chạy lệnh dưới (gõ `RESET` khi lệnh hỏi "Gõ RESET để quên PIN
  hiện tại"), mở app và đặt PIN mới bằng mật khẩu đăng nhập.
  ```powershell
  $env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py reset_pin
  ```
- **Quên mật khẩu đăng nhập**:
  ```powershell
  $env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py changepassword <tên-đăng-nhập>
  ```
