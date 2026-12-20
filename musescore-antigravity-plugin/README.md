# MuseScore Antigravity Plugin

ปลั๊กอินสำหรับ **Google Antigravity** ที่เชื่อมต่อกับ **MuseScore Studio 4.x** แบบเรียลไทม์ผ่าน Local MCP Server (`stdio`) และ HTTP Polling Bridge (`http://127.0.0.1:8765`) โดยไม่ต้องใช้ `QtWebSockets`

## ความสามารถหลัก
- อ่านข้อมูลสกอร์เพลง (ชื่อเพลง, คีย์, อัตราจังหวะ, Tempo, รายชื่อเครื่องดนตรี/Part, จำนวนห้อง)
- อ่านโน้ต คอร์ด ตัวหยุด และสัญลักษณ์คอร์ด (`Element.HARMONY`) ตามช่วงห้องที่กำหนด
- เพิ่มโน้ต คอร์ด และตัวหยุด พร้อมครอบด้วย `curScore.startCmd()` / `curScore.endCmd()` ทุกครั้งเพื่อให้กด Undo (`Ctrl+Z` / `Cmd+Z`) ได้ปลอดภัย
- ใส่สัญลักษณ์คอร์ด (`Element.HARMONY`) ตามห้องและจังหวะที่ระบุ
- เปลี่ยนคีย์ (Transpose) โน้ตในช่วงห้องที่กำหนด โดยรักษา enharmonic spelling ด้วย `tpc1`/`tpc2`
- มาพร้อมสกิล `musescore-arranger` ที่กำกับขั้นตอนการสำรวจเพลง วางแผนก่อนแก้เกิน 4 ห้อง และตรวจช่วงเสียงเครื่องดนตรี

## โครงสร้างโปรเจกต์
```text
musescore-antigravity-plugin/
├── plugin.json                        # Metadata ของ Antigravity Plugin
├── mcp_config.json                    # ตัวอย่างตั้งค่า stdio MCP Server (แก้ path ก่อนใช้)
├── .gitignore
├── skills/
│   └── musescore-arranger/
│       └── SKILL.md                   # กฎและขั้นตอนการทำงานดนตรีสำหรับ Agent
├── server/
│   ├── pyproject.toml                 # รายการ dependency (mcp / FastMCP)
│   ├── uv.lock                        # Lockfile สำหรับ uv
│   ├── server.py                      # MCP Server + Local HTTP Bridge (127.0.0.1:8765)
│   └── test_server.py                 # Automated tests จำลอง MuseScore client
├── musescore-plugin/
│   └── musescore-bridge.qml           # ปลั๊กอิน QML สำหรับ MuseScore Studio 4.x
└── README.md
```

## วิธีติดตั้ง

### 1. ติดตั้ง Dependency ฝั่ง Python
ต้องมี [`uv`](https://docs.astral.sh/uv/) หรือ Python 3.11+

```bash
cd server
uv sync
```
*(แนะนำให้ใช้ Python 3.12 หากเครื่องมีหลายเวอร์ชัน: `uv venv --python 3.12 .venv` แล้วตามด้วย `uv sync --active`)*

### 2. แก้ไข path ใน `mcp_config.json`
แทนที่ `<PATH_TO_PLUGIN>` ด้วย path จริงของโฟลเดอร์ `musescore-antigravity-plugin` ในเครื่องคุณ:
- **Windows:** `<PATH_TO_PLUGIN>/server/.venv/Scripts/python.exe` (ใช้ `\\` หรือ `/` ใน JSON ก็ได้)
- **macOS / Linux:** `<PATH_TO_PLUGIN>/server/.venv/bin/python`

### 3. ติดตั้งปลั๊กอิน QML ใน MuseScore Studio 4
คัดลอก `musescore-plugin/musescore-bridge.qml` ไปไว้ในโฟลเดอร์ Plugins ของ MuseScore:
- **Windows:** `%USERPROFILE%\Documents\MuseScore4\Plugins\`
- **macOS:** `~/Documents/MuseScore4/Plugins/`
- **Linux:** `~/Documents/MuseScore4/Plugins/`

จากนั้นในโปรแกรม **MuseScore Studio 4**:
1. เปิดเมนู **Plugins → Plugin Manager...**
2. กด **Reload plugins** (หากยังไม่เห็นชื่อ)
3. ติ๊กเลือก **Antigravity Bridge** แล้วกด **OK**
4. เปิดไฟล์สกอร์เพลง แล้วไปที่ **Plugins → Composing/Arranging Tools → Antigravity Bridge** (เปิดหน้าต่างค้างไว้ระหว่างใช้งาน)

### 4. ติดตั้งปลั๊กอินใน Google Antigravity
คัดลอกไฟล์ปลั๊กอิน (`plugin.json`, `mcp_config.json`, `README.md`, `skills/`, `musescore-plugin/`) เป็นโฟลเดอร์จริงไปไว้ที่:
- **Windows:** `%USERPROFILE%\.gemini\config\plugins\musescore-antigravity-plugin`
- **macOS / Linux:** `~/.gemini/config/plugins/musescore-antigravity-plugin`

> **หมายเหตุ (Windows):** หลีกเลี่ยงการใช้ NTFS Junction เนื่องจากตัวสแกนปลั๊กอินของ Antigravity ข้าม reparse point; ใช้การคัดลอกเป็นโฟลเดอร์จริงแทน และให้ `mcp_config.json` ชี้ไปยังโฟลเดอร์ `server/` ของคุณ

ตัวอย่างคำสั่ง PowerShell (Windows):
```powershell
$src = "C:\path\to\musescore-antigravity-plugin"
$dst = "$env:USERPROFILE\.gemini\config\plugins\musescore-antigravity-plugin"
New-Item -ItemType Directory -Path $dst -Force | Out-Null
Copy-Item "$src\plugin.json","$src\mcp_config.json","$src\README.md" $dst -Force
Copy-Item "$src\skills","$src\musescore-plugin" $dst -Recurse -Force
```

## เครื่องมือ MCP ที่มีให้ใช้งาน
| Tool | คำอธิบาย |
| --- | --- |
| `ping_musescore` | เช็กว่าปลั๊กอินใน MuseScore เปิดและเชื่อมต่ออยู่หรือไม่ |
| `get_score_info` | อ่านชื่อเพลง, คีย์, อัตราจังหวะ, Tempo (BPM), รายชื่อ Part และจำนวนห้อง |
| `read_measures` | อ่านโน้ต, คอร์ด, ตัวหยุด (เลือกได้) และสัญลักษณ์คอร์ดในช่วงห้องที่กำหนด |
| `add_notes` | เพิ่มโน้ต, คอร์ด หรือตัวหยุดลงใน Part/Staff/Voice และห้อง/จังหวะที่ระบุ |
| `add_chord_symbols` | ใส่สัญลักษณ์คอร์ด (`Element.HARMONY`) ตามห้องและจังหวะที่ระบุ |
| `transpose_range` | เปลี่ยนคีย์โน้ตในช่วงห้องที่ระบุตามจำนวน semitones (รักษา enharmonic spelling ด้วย `tpc1`/`tpc2`) |

## การรัน Automated Test
```bash
# Windows
server\.venv\Scripts\python.exe -m unittest discover -s server -p "test_*.py" -v

# macOS / Linux
server/.venv/bin/python -m unittest discover -s server -p "test_*.py" -v
```

## การแก้ปัญหาเบื้องต้น
- **สถานะขึ้น `Disconnected`:** ตรวจสอบว่า Antigravity เปิด MCP Server แล้ว และ URL ในหน้าต่าง *Antigravity Bridge* ตรงกับ `http://127.0.0.1:8765`
- **Port 8765 ชน:** เปลี่ยน `MUSESCORE_BRIDGE_PORT` ใน `mcp_config.json` และแก้ URL ในหน้าต่างปลั๊กอิน (กด Stop Polling → แก้ URL → Start Polling)
- **ไม่มีสกอร์เปิดอยู่:** ปลั๊กอินจะไม่ค้างหรือเด้งหลุด แต่จะส่ง error กลับอย่างปลอดภัยว่า `No score is currently open in MuseScore Studio.`
