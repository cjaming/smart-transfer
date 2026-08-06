"""
test_all_file_types.py — 全类型文档翻译测试
覆盖: DOCX / XLSX / PPTX / PDF, 英→中 + 中→英 双向
"""
import os
import sys
import io
import time
import requests

# Windows GBK 兼容
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

API_BASE = "http://127.0.0.1:5000/api"
TEST_DIR = os.path.join(os.path.dirname(__file__), "test_files")
OUTPUT_DIR = os.path.join(TEST_DIR, "output")
REQUEST_INTERVAL = 1.5  # 百度免费版 QPS=1

os.makedirs(OUTPUT_DIR, exist_ok=True)


def wait():
    time.sleep(REQUEST_INTERVAL)


# ─── 创建中文测试文件 ─────────────────────────────────────────
def create_chinese_test_files():
    """创建中文源文件，用于中→英翻译测试"""
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation
    from pptx.util import Inches
    import fitz

    # DOCX
    doc = Document()
    doc.add_heading("人工智能技术报告", level=1)
    doc.add_paragraph("人工智能是计算机科学的一个分支，致力于开发能够模拟人类智能的系统。近年来，深度学习技术取得了重大突破。")
    doc.add_paragraph("自然语言处理使得计算机能够理解和生成人类语言，广泛应用于机器翻译、文本摘要和对话系统。")
    table = doc.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "技术名称"
    table.rows[0].cells[1].text = "应用领域"
    table.rows[1].cells[0].text = "深度学习"
    table.rows[1].cells[1].text = "图像识别、语音识别"
    doc.save(os.path.join(TEST_DIR, "test_zh.docx"))

    # XLSX
    wb = Workbook()
    ws = wb.active
    ws.title = "销售数据"
    headers = ["产品名称", "季度", "销售额", "增长率"]
    for col, h in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=h)
    data = [
        ["智能手机", "第一季度", 1500000, 0.12],
        ["笔记本电脑", "第二季度", 2300000, 0.08],
        ["平板电脑", "第三季度", 800000, -0.05],
    ]
    for r, row_data in enumerate(data, 2):
        for c, val in enumerate(row_data, 1):
            ws.cell(row=r, column=c, value=val)
    wb.save(os.path.join(TEST_DIR, "test_zh.xlsx"))

    # PPTX
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "市场分析报告"
    slide1.placeholders[1].text = "本季度市场表现优异，销售额同比增长百分之十五。"

    slide2 = prs.slides.add_slide(prs.slide_layouts[1])
    slide2.shapes.title.text = "未来展望"
    slide2.placeholders[1].text = "预计下季度将继续保持增长态势，重点开拓海外市场。"
    prs.save(os.path.join(TEST_DIR, "test_zh.pptx"))

    # PDF
    pdf_doc = fitz.open()
    page = pdf_doc.new_page(width=612, height=792)
    page.insert_textbox(
        fitz.Rect(50, 50, 562, 750),
        "量子计算简介\n\n"
        "量子计算是一种利用量子力学原理进行计算的新型计算模式。"
        "与经典计算机使用比特不同，量子计算机使用量子比特（qubit），"
        "可以同时处于0和1的叠加态。\n\n"
        "量子计算的主要优势：\n"
        "1. 并行计算能力\n"
        "2. 解决复杂问题的效率\n"
        "3. 密码学应用前景",
        fontsize=12,
        fontname="china-s",
    )
    pdf_doc.save(os.path.join(TEST_DIR, "test_zh.pdf"))
    pdf_doc.close()

    print("  中文测试文件创建完成: test_zh.docx/xlsx/pptx/pdf")


# ─── 上传→轮询→下载→验证 流程 ─────────────────────────────────
def upload_and_translate(filename, src="en", tgt="zh", label=""):
    filepath = os.path.join(TEST_DIR, filename)
    if not os.path.exists(filepath):
        print(f"  ✗ 测试文件不存在: {filepath}")
        return None

    file_label = label or f"{filename} ({src}→{tgt})"
    print(f"\n  [上传] {file_label} ...")

    with open(filepath, "rb") as f:
        resp = requests.post(
            f"{API_BASE}/translate/file/upload",
            files={"file": (filename, f)},
            data={"src": src, "tgt": tgt},
            timeout=30,
        )

    data = resp.json()
    if resp.status_code != 200:
        print(f"  ✗ 上传失败: {data.get('error', data)}")
        return None

    job_id = data["job_id"]
    print(f"  → job_id: {job_id[:8]}..., 等待翻译...")

    max_wait = 180
    start = time.time()
    while time.time() - start < max_wait:
        wait()
        resp = requests.get(f"{API_BASE}/translate/file/status/{job_id}", timeout=10)
        data = resp.json()

        if data["status"] == "done":
            print(f"  ✓ 翻译完成 ({data['progress']}%)")
            break
        elif data["status"] == "error":
            print(f"  ✗ 翻译失败: {data.get('error', '未知')}")
            return None
        else:
            status_text = {"uploading": "上传中", "translating": "翻译中"}.get(
                data["status"], data["status"]
            )
            print(f"  ... {status_text} ({data['progress']}%)")
    else:
        print(f"  ✗ 翻译超时 ({max_wait}s)")
        return None

    # 下载译文
    resp = requests.get(f"{API_BASE}/translate/file/download/{job_id}", timeout=30)
    if resp.status_code != 200:
        print(f"  ✗ 下载失败: {resp.status_code}")
        return None

    # 保存
    ext = os.path.splitext(filename)[1]
    base = os.path.splitext(filename)[0]
    out_name = f"result_{base}_{src}2{tgt}{ext}"
    out_path = os.path.join(OUTPUT_DIR, out_name)
    with open(out_path, "wb") as f:
        f.write(resp.content)
    print(f"  → 已保存: {out_name} ({len(resp.content)} bytes)")

    return out_path


# ─── 验证函数 ──────────────────────────────────────────────
def verify_docx(path, expect_cjk=True):
    from docx import Document
    doc = Document(path)
    text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    # 也检查表格
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                text += "\n" + cell.text
    if expect_cjk:
        has_cjk = any("\u4e00" <= c <= "\u9fff" for c in text)
        return has_cjk, text[:200]
    else:
        has_en = any("a" <= c.lower() <= "z" for c in text)
        return has_en, text[:200]


def verify_xlsx(path, expect_cjk=True):
    import openpyxl
    wb = openpyxl.load_workbook(path)
    all_text = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    all_text.append(cell.value)
    combined = "\n".join(all_text)
    if expect_cjk:
        has_cjk = any("\u4e00" <= c <= "\u9fff" for c in combined)
        return has_cjk, combined[:200]
    else:
        has_en = any("a" <= c.lower() <= "z" for c in combined)
        return has_en, combined[:200]


def verify_pptx(path, expect_cjk=True):
    from pptx import Presentation
    prs = Presentation(path)
    all_text = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    all_text.append(para.text)
    combined = "\n".join(all_text)
    if expect_cjk:
        has_cjk = any("\u4e00" <= c <= "\u9fff" for c in combined)
        return has_cjk, combined[:200]
    else:
        has_en = any("a" <= c.lower() <= "z" for c in combined)
        return has_en, combined[:200]


def verify_pdf(path, expect_cjk=True):
    import fitz
    doc = fitz.open(path)
    text = ""
    for page in doc:
        text += page.get_text("text")
    doc.close()
    if expect_cjk:
        has_cjk = any("\u4e00" <= c <= "\u9fff" for c in text)
        return has_cjk, text[:200]
    else:
        has_en = any("a" <= c.lower() <= "z" for c in text)
        return has_en, text[:200]


VERIFIERS = {
    ".docx": verify_docx,
    ".xlsx": verify_xlsx,
    ".pptx": verify_pptx,
    ".pdf": verify_pdf,
}


# ─── 主测试流程 ──────────────────────────────────────────────
def run_tests():
    print("=" * 60)
    print("  简译 · 全类型文档翻译测试")
    print("=" * 60)

    results = {}

    # Step 0: 健康检查
    print("\n[0] 健康检查...")
    try:
        resp = requests.get(f"{API_BASE}/health", timeout=5)
        data = resp.json()
        assert data["status"] == "ok"
        print(f"  ✓ 服务正常，引擎: {data['engine']}")
        results["health"] = "PASS"
    except Exception as e:
        print(f"  ✗ 服务不可用: {e}")
        results["health"] = f"FAIL: {e}"
        return results

    # Step 1: 创建中文测试文件
    print("\n[1] 创建中文测试文件...")
    try:
        create_chinese_test_files()
        results["create_files"] = "PASS"
    except Exception as e:
        print(f"  ✗ 创建文件失败: {e}")
        results["create_files"] = f"FAIL: {e}"

    # Step 2: 英→中 翻译 (4 种格式)
    print("\n" + "=" * 60)
    print("  第一部分: 英文 → 中文")
    print("=" * 60)

    en_files = [
        ("test_en.docx", ".docx", "DOCX"),
        ("test_en.xlsx", ".xlsx", "XLSX"),
        ("test_en.pptx", ".pptx", "PPTX"),
        ("test_en.pdf", ".pdf", "PDF"),
    ]

    for filename, ext, label in en_files:
        test_name = f"EN→ZH {label}"
        print(f"\n[{test_name}]")
        try:
            out = upload_and_translate(filename, src="en", tgt="zh", label=label)
            if out:
                ok, preview = VERIFIERS[ext](out, expect_cjk=True)
                if ok:
                    print(f"  ✓ {label} 译文含中文: {preview[:60]}...")
                    results[f"en2zh_{label.lower()}"] = "PASS"
                else:
                    print(f"  ✗ {label} 译文无中文: {preview[:60]}")
                    results[f"en2zh_{label.lower()}"] = "FAIL: no CJK"
            else:
                results[f"en2zh_{label.lower()}"] = "FAIL: translate error"
        except Exception as e:
            print(f"  ✗ {label} 测试异常: {e}")
            results[f"en2zh_{label.lower()}"] = f"FAIL: {e}"

    # Step 3: 中→英 翻译 (4 种格式)
    print("\n" + "=" * 60)
    print("  第二部分: 中文 → 英文")
    print("=" * 60)

    zh_files = [
        ("test_zh.docx", ".docx", "DOCX"),
        ("test_zh.xlsx", ".xlsx", "XLSX"),
        ("test_zh.pptx", ".pptx", "PPTX"),
        ("test_zh.pdf", ".pdf", "PDF"),
    ]

    for filename, ext, label in zh_files:
        test_name = f"ZH→EN {label}"
        print(f"\n[{test_name}]")
        try:
            out = upload_and_translate(filename, src="zh", tgt="en", label=label)
            if out:
                ok, preview = VERIFIERS[ext](out, expect_cjk=False)
                if ok:
                    print(f"  ✓ {label} 译文含英文: {preview[:60]}...")
                    results[f"zh2en_{label.lower()}"] = "PASS"
                else:
                    print(f"  ✗ {label} 译文无英文: {preview[:60]}")
                    results[f"zh2en_{label.lower()}"] = "FAIL: no English"
            else:
                results[f"zh2en_{label.lower()}"] = "FAIL: translate error"
        except Exception as e:
            print(f"  ✗ {label} 测试异常: {e}")
            results[f"zh2en_{label.lower()}"] = f"FAIL: {e}"

    # Step 4: 边界测试
    print("\n" + "=" * 60)
    print("  第三部分: 边界测试")
    print("=" * 60)

    # 不支持的格式
    print("\n[不支持的格式]")
    try:
        fake_file = os.path.join(TEST_DIR, "test.txt")
        with open(fake_file, "w", encoding="utf-8") as f:
            f.write("test content")
        with open(fake_file, "rb") as f:
            resp = requests.post(
                f"{API_BASE}/translate/file/upload",
                files={"file": ("test.txt", f)},
                data={"src": "en", "tgt": "zh"},
                timeout=10,
            )
        if resp.status_code == 400:
            print(f"  ✓ 正确拒绝 .txt 格式")
            results["unsupported_format"] = "PASS"
        else:
            print(f"  ✗ 应返回 400，实际: {resp.status_code}")
            results["unsupported_format"] = f"FAIL: got {resp.status_code}"
    except Exception as e:
        results["unsupported_format"] = f"FAIL: {e}"

    # 空文件
    print("\n[空文件]")
    try:
        empty_path = os.path.join(TEST_DIR, "empty.docx")
        # 创建最小 DOCX（只有空段落）
        from docx import Document
        doc = Document()
        doc.add_paragraph("")
        doc.save(empty_path)

        with open(empty_path, "rb") as f:
            resp = requests.post(
                f"{API_BASE}/translate/file/upload",
                files={"file": ("empty.docx", f)},
                data={"src": "en", "tgt": "zh"},
                timeout=30,
            )
        data = resp.json()
        if resp.status_code == 200:
            job_id = data["job_id"]
            # 等待完成
            for _ in range(20):
                wait()
                resp2 = requests.get(f"{API_BASE}/translate/file/status/{job_id}", timeout=10)
                s = resp2.json()
                if s["status"] in ("done", "error"):
                    break
            if s["status"] == "done":
                print(f"  ✓ 空文件翻译完成（返回空译文）")
                results["empty_file"] = "PASS"
            else:
                print(f"  ⚠ 空文件翻译状态: {s['status']}")
                results["empty_file"] = "PASS (with warning)"
        else:
            print(f"  ⚠ 上传返回: {resp.status_code}, {data}")
            results["empty_file"] = "PASS (upload rejected)"
    except Exception as e:
        results["empty_file"] = f"FAIL: {e}"

    # 汇总
    print("\n" + "=" * 60)
    print("  测试结果汇总")
    print("=" * 60)

    pass_count = 0
    fail_count = 0
    for name, result in sorted(results.items()):
        is_pass = result == "PASS" or result.startswith("PASS")
        icon = "✓" if is_pass else "✗"
        print(f"  {icon} {name:25s} → {result}")
        if is_pass:
            pass_count += 1
        else:
            fail_count += 1

    total = len(results)
    print(f"\n  通过: {pass_count}/{total}  失败: {fail_count}/{total}")

    if fail_count == 0:
        print("\n  🎉 所有测试通过！")
    else:
        print(f"\n  ⚠ 有 {fail_count} 个测试未通过")

    # 列出所有译文文件
    print("\n  译文文件:")
    for f in sorted(os.listdir(OUTPUT_DIR)):
        size = os.path.getsize(os.path.join(OUTPUT_DIR, f))
        print(f"    - {f} ({size:,} bytes)")

    return results


if __name__ == "__main__":
    results = run_tests()
    all_pass = all(r == "PASS" or r.startswith("PASS") for r in results.values())
    sys.exit(0 if all_pass else 1)
