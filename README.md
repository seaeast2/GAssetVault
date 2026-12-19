# GAssetVault

Game Asset 관리용 독립형(Standalone) 에셋 볼트 & AI 레벨 디자인 연동 서버 (`Google Drive` · `rclone` · `로컬 HDD/NAS` 지원).

![GAssetVault 설정 및 정보 화면에서 로컬 HDD·NAS와 Google Drive 저장소를 선택하고 캐시 용량과 교체 정책을 설정하는 모습](docs/images/settings.png)

---

**설치 및 실행** · [Linux](#linux-설치와-사용) · [Windows](#windows-빠른-시작)

두 운영체제 모두 배포판에는 Python이 포함되어 있습니다. 파일명의 `0.0.3`은 설치할 버전에 맞게 바꾸세요.

## AI 에이전트 연동 매뉴얼

외부 AI 에이전트(Antigravity, Cursor, Claude Code, `REngine` 내장 AI 등)는 **MCP (`stdio`)** 또는 **HTTP REST API (`http://127.0.0.1:7878`)** 두 가지 방식으로 `GAssetVault`를 사용할 수 있습니다. 두 방식은 동일한 로컬 DB(`vault.db`)와 ~100 MiB Storage Pack 캐시(`cache/packs/`)를 공유합니다.

### 1. 권장 AI 작업 워크플로우

1. **검색 (네트워크 0회, 로컬 즉시 응답):** `search_assets` / `POST /search`로 에셋 후보를 찾습니다.
2. **규격·캐시 상태 확인:** 응답에 포함된 `bounds_meters`(`[가로, 높이, 깊이]`, 미터), `pivot`(`bottom_center` 등), `placement_type`(`floor_tile`, `floor_prop`, `wall_mounted` 등), `is_cached`, `pack_size_bytes`를 확인합니다.
   - 같은 조건이면 이미 `is_cached: true`인 에셋을 우선 선택하면 다운로드 지연 없이 즉시 임포트할 수 있습니다.
3. **임포트:** `import_asset` / `POST /import`에 `asset_id`, `target_dir`, `engine_profile`(`bevy` | `unity` | `unreal` | `generic`), 선택적 `project_id`를 전달합니다.
   - 캐시 히트 시 즉시 추출/복사됩니다.
   - 캐시 미스 시 해당 에셋이 속한 ~100 MiB Storage Pack을 자동 다운로드·SHA-256 검증 후 필요한 에셋(및 PBR 텍스처 의존성)만 추출해 `target_dir`에 배치합니다.
4. **엔진 배치:** 반환된 `exported_file`, `bounds_meters`, `pivot`, `scale_hint`(예: Unreal은 `m → cm`용 `100.0`, Bevy/Unity는 `1.0`)를 이용해 겹치지 않게 스폰/배치합니다.
5. **핵심 팩 고정(선택):** 프로젝트에서 반복 사용하는 팩은 `pin_pack` / `POST /cache/packs/{id}/pin`으로 고정하면 캐시 교체(Eviction)에서 보호됩니다.

---

### 2. MCP 서버 연동 (`stdio` 방식)

AI 클라이언트 설정 파일에 아래 항목을 등록하면, 에이전트가 필요할 때 자동으로 프로세스를 실행해 연결합니다.

- **개발 환경 (`.venv`)**
```json
{
  "mcpServers": {
    "gasset-vault": {
      "command": "D:\\Works\\Python\\GAssetVault\\.venv\\Scripts\\gasset-vault.exe",
      "args": ["mcp"],
      "env": {
        "GASSET_VAULT_DATA_DIR": "D:\\Works\\GAssetVaultData"
      }
    }
  }
}
```

- **Windows 인스톨러 설치 환경 (`gasset-vault-cli.exe`)**
```json
{
  "mcpServers": {
    "gasset-vault": {
      "command": "%LOCALAPPDATA%\\Programs\\GAssetVault\\gasset-vault-cli.exe",
      "args": ["mcp"]
    }
  }
}
```

#### 제공되는 MCP 도구
| 도구명 | 주요 인자 | 설명 |
| :--- | :--- | :--- |
| `search_assets` | `query`, `asset_type`(`3d`/`texture`/`audio`), `pack_name`, `limit` | 로컬 FTS5 검색. `description`, `bounds_meters`, `pivot`, `placement_type`, `thumbnail_url`, `is_cached`, `pack_size_bytes`, `estimated_download_bytes` 반환 |
| `get_asset_details` | `asset_id` | 단일 에셋 전체 메타데이터, 캐시 상태, 소속 `storage_pack_id` 조회 |
| `import_asset` | `asset_id`, `target_dir`, `engine_profile`(`bevy`/`unity`/`unreal`/`generic`), `filename`, `project_id`, `include_dependencies` | 에셋을 대상 폴더로 추출/복사 (캐시 미스 시 ~100 MiB Storage Pack 자동 다운로드). `exported_file`, `scale_hint`, `cache_hit`, `download_ms`, `extract_ms`, `dependencies` 반환 |
| `list_packs` | *(없음)* | 인제스트된 원본 Source Pack 목록 조회 |
| `get_cache_status` | *(없음)* | 로컬 캐시 히트율, 사용 용량, 캐시된 Storage Pack 목록 및 점수 조회 |
| `pin_pack` | `storage_pack_id`, `pinned`, `reason` | 자주 사용하는 Storage Pack을 캐시에 고정/해제 |

---

### 3. HTTP REST API 연동 (`REngine` · 커스텀 AI 에이전트)

기본 주소: `http://127.0.0.1:7878` (`gasset-vault tray` 또는 `gasset-vault serve` 실행 중)

#### 핵심 엔드포인트
| 메서드 · 경로 | 설명 |
| :--- | :--- |
| `GET /health` | 서버 상태, 버전, 저장소 백엔드, 에셋/Storage Pack 수 확인 |
| `POST /search` | 키워드·타입·팩 필터 검색 (+ 캐시 상태 메타데이터) |
| `GET /assets/{asset_id}` | 에셋 상세 정보 조회 |
| `GET /assets/{asset_id}/thumbnail` | 로컬 썸네일 이미지(`PNG`) 반환 |
| `GET /assets/{asset_id}/file?prefer_glb=true` | 에셋 파일 스트리밍 (`bevy`/웹 미리보기용 GLB 우선) |
| `POST /import` | 대상 프로젝트 폴더로 에셋 추출·배치 (`engine_profile` 적용) |
| `GET /cache/status` | 캐시 히트율 및 팩별 점수/고정 상태 조회 |
| `POST /cache/packs/{storage_pack_id}/pin` | Storage Pack 고정 (`DELETE`로 해제) |
| `GET /settings` · `PUT /settings` | 현재 설정/시스템 정보 조회 및 변경 |

#### `POST /search` 예시
```json
// 요청
{
  "query": "chair",
  "asset_type": "3d",
  "limit": 5
}
```
```json
// 응답 (items[0] 요약)
{
  "id": "74411b69-f169-5327-8fa5-a57d906a0bef",
  "name": "SO_Chair01",
  "asset_type": "3d",
  "ext": "fbx",
  "bounds_meters": [1.2388, 1.2388, 2.2695],
  "pivot": "bottom_center",
  "placement_type": "floor_prop",
  "thumbnail_url": "/assets/74411b69-f169-5327-8fa5-a57d906a0bef/thumbnail",
  "storage_pack_id": 18,
  "pack_size_bytes": 19854484,
  "is_cached": false,
  "estimated_download_bytes": 19854484
}
```

#### `POST /import` 예시
```json
// 요청
{
  "asset_id": "74411b69-f169-5327-8fa5-a57d906a0bef",
  "target_dir": "D:/Works/Rust/REngine/assets/imported",
  "engine_profile": "bevy",
  "project_id": "REngine:office_demo",
  "include_dependencies": true
}
```
```json
// 응답
{
  "asset_id": "74411b69-f169-5327-8fa5-a57d906a0bef",
  "name": "SO_Chair01",
  "engine_profile": "bevy",
  "exported_file": "D:\\Works\\Rust\\REngine\\assets\\imported\\SO_Chair01.glb",
  "relative_asset_path": "SO_Chair01.glb",
  "bounds_meters": [1.2388, 1.2388, 2.2695],
  "pivot": "bottom_center",
  "placement_type": "floor_prop",
  "scale_hint": 1.0,
  "storage_pack_id": 18,
  "cache_hit": true,
  "download_ms": 0,
  "extract_ms": 12,
  "dependencies": []
}
```

#### `engine_profile`별 동작 규칙
| `engine_profile` | 우선 포맷 | `scale_hint` | 비고 |
| :--- | :--- | ---: | :--- |
| `bevy` (`REngine`) | `glb` (`1m, Y-up`) | `1.0` | Bevy 네이티브 로드용 기본값 |
| `unity` | 원본(`fbx` 등) | `1.0` (원본이 `cm`면 `0.01`) | Unity Humanoid/원본 호환 |
| `unreal` | 원본(`fbx` 등) | `100.0` (원본이 `m`면) | Unreal `1cm` 단위계 보정 |
| `generic` | `glb` | `1.0` | 일반 도구/뷰어용 |

---

## Linux 설치와 사용

Ubuntu x86_64에서 **사용자 설치판과 deb 중 한 가지**를 선택하세요. 아래 예시는 0.0.3 기준입니다. 릴리스의 `SHA256SUMS`와 선택한 파일을 같은 폴더에 받은 뒤 `sha256sum --ignore-missing -c SHA256SUMS`로 확인합니다.

### 프로젝트에서 직접 빌드한 경우

프로젝트 루트에서 **아래 두 방법 중 하나만** 실행하세요. 이미 빌드했다면 다시 빌드할 필요가 없습니다.

**`./build_linux.sh`로 빌드한 경우**에는 일반 사용자 권한으로 설치합니다.

```bash
./dist/GAssetVault/install.sh
~/.local/bin/gasset-vault desktop
```

새 터미널에서도 `gasset-vault` 명령을 사용하려면 셸 설정 파일(예: `~/.bashrc`)에 `export PATH="$HOME/.local/bin:$PATH"`를 추가하세요.

**`./build_linux.sh --deb`로 빌드한 경우**에는 Ubuntu 패키지로 설치할 수 있습니다.

```bash
sudo apt install ./dist/gasset-vault_0.0.3_amd64.deb
gasset-vault desktop
```

설치 후에는 앱 메뉴에서 **GAssetVault**를 열어도 됩니다. 브라우저가 열리지 않으면 서버가 실행 중인 상태에서 [웹 UI](http://127.0.0.1:7878)에 접속하세요.

### 내려받은 tar.gz로 사용자 설치 또는 압축 해제 후 실행

```bash
tar -xzf GAssetVault-0.0.3-linux-x86_64.tar.gz
./GAssetVault/install.sh
export PATH="$HOME/.local/bin:$PATH"
gasset-vault desktop
```

설치 없이 실행하려면 압축을 푼 디렉터리를 통째로 유지하고 `./GAssetVault/gasset-vault-cli serve`를 실행하세요. 업데이트할 때는 새 압축 파일을 빈 디렉터리에 풀어 설치 스크립트를 다시 실행합니다. 제거하거나 deb로 전환할 때는 `~/.local/opt/gasset-vault/current/uninstall.sh`를 실행합니다.

### 내려받은 deb로 Ubuntu 시스템 설치

```bash
sudo apt install ./gasset-vault_0.0.3_amd64.deb
systemctl --user daemon-reload
gasset-vault desktop
```

업데이트 시 실행 중인 서버와 MCP를 종료한 뒤 새 버전의 deb로 같은 절차를 따르세요. 제거 전에 자동 실행을 사용 중이면 `systemctl --user disable --now gasset-vault.service`를 실행하고 `sudo apt remove gasset-vault`로 제거합니다. 두 설치 방식 모두 사용자 데이터는 보존합니다.

### 로그인 시 자동 실행 및 서비스 관리

직접 실행한 서버는 터미널에서 Ctrl+C로 종료한 다음, 일반 사용자로 아래 명령을 실행하세요.

```bash
systemctl --user daemon-reload
systemctl --user enable --now gasset-vault.service
systemctl --user status gasset-vault.service
```

서버를 재시작하려면 `systemctl --user restart gasset-vault.service`, 자동 실행을 해제하고 서버를 중지하려면 `systemctl --user disable --now gasset-vault.service`를 사용하세요. 실행 로그는 `journalctl --user -u gasset-vault.service -f`로 확인합니다.

### 서버와 에셋 공유

- `desktop`은 같은 볼트가 실행 중이면 브라우저만 엽니다. 직접 시작한 서버는 터미널에서 Ctrl+C로 종료합니다. GUI가 없는 환경에서는 `gasset-vault serve`로 실행하고 [웹 UI](http://127.0.0.1:7878)를 이용하세요.
- MCP는 `gasset-vault mcp`로 실행합니다. 설정 탭에 실제 CLI 경로가 표시됩니다. `tray --open`은 선택 기능이며 데스크톱 환경에 따라 메뉴나 아이콘이 제한될 수 있습니다. 파일 선택 창이 열리지 않으면 서버의 절대 경로를 직접 입력하세요.
- 사용자 데이터는 기본적으로 `~/.gasset_vault`에 저장됩니다. 다른 위치를 쓰려면 `GASSET_VAULT_DATA_DIR`을 지정합니다. systemd로 실행할 때는 `systemctl --user edit gasset-vault.service`의 `[Service]`에 `Environment=GASSET_VAULT_DATA_DIR=/절대/경로`를 넣고 서비스를 재시작하세요.
- 설정에서 로컬 저장소를 선택하고 각 PC에 마운트한 동일한 공유 폴더를 지정합니다. 예를 들어 Linux에서는 `/mnt/nas/GAssetVault`를 지정합니다. 각 PC의 DB와 캐시 디렉터리는 분리합니다. Blender는 변환에, rclone은 해당 저장소 사용 시 필요합니다.

**공유 저장소에는 한 대에서만 게시하세요.** 등록 PC에서 `ingest`, `pack build`, `sync push` 순서로 실행합니다. 다른 PC에서는 서버·트레이·MCP를 종료하고 `gasset-vault sync pull-index`로 인덱스를 받은 뒤 서버를 다시 시작합니다. Godot은 `generic`으로 가져오고 대상 경로는 서버가 실행되는 PC의 프로젝트 폴더로 지정합니다.

`pull-index`는 로컬 변경을 병합하지 않고 인덱스를 교체합니다. 신뢰하는 local 또는 rclone 저장소만 사용하세요. OAuth 단독 다운로드는 지원하지 않습니다. 체크섬이나 DB 검사에 실패하면 게시 완료 후 재시도하세요. 기존 DB가 있으면 출력된 `backup` 경로에 보존됩니다. 복원하려면 모든 관련 프로세스를 종료하고 현재 DB를 별도 보관한 후 백업을 `vault.db`로 복사하세요.

### Linux 빌드와 검증

Linux x86_64에서 실행합니다. **Python을 미리 설치할 필요가 없습니다.** 빌드 스크립트는 64비트 Python 3.12를 우선 찾고, 3.11 이상 호환 버전도 사용합니다. Python이 없거나 32비트 버전만 있으면 64비트 Python 3.12를 `build/linux-tools/python/`에 자동으로 준비합니다. 다음 빌드에서도 이 설치를 재사용합니다.

첫 빌드에는 인터넷 연결이 필요합니다. 필요한 경우 `curl` 또는 `wget`으로 고정 버전의 uv를 내려받아 SHA-256을 확인한 후 `build/linux-tools/`에서 실행합니다. 시스템 Python과 셸 설정은 변경하지 않습니다. 빌드에는 binutils, tar, gzip이 필요하며 deb를 만들려면 dpkg-deb도 필요합니다.

```bash
./build_linux.sh               # 테스트, 번들 검증, tar.gz
./build_linux.sh --deb         # deb까지 빌드
scripts/linux/check_install.sh dist/GAssetVault-0.0.3-linux-x86_64.tar.gz
```

특정 Python을 사용하려면 `PYTHON=/경로/python3 ./build_linux.sh`로 지정하세요. 명시한 인터프리터가 64비트 Python 3.11 이상이 아니면 빌드를 중단합니다. 기존 가상환경의 Python 경로가 달라지면 이전 환경을 `build/previous-venv.*/`에 보존하고 새 환경을 만듭니다. 빌드 결과와 체크섬은 `dist/`에 생성됩니다. Ubuntu 24.04에서 로컬 검증했습니다. CI에서는 Ubuntu 22.04에서 빌드해 22.04와 24.04에서 각각 검증합니다. GNOME/KDE 트레이, 실제 NAS와 Google Drive는 별도 환경 검증이 필요합니다.

## Windows 빠른 시작

### 설치 프로그램으로 설치 및 실행

1. 릴리스에서 받은 `GAssetVault-Setup-0.0.3.exe`를 더블클릭하세요. 직접 빌드했다면 프로젝트의 `dist\GAssetVault-Setup-0.0.3.exe`를 실행하세요.
2. 기본 설치 경로는 `%LOCALAPPDATA%\Programs\GAssetVault`입니다. 필요하면 바탕 화면 바로가기와 Windows 로그인 시 트레이 자동 실행 옵션을 선택하세요.
3. 설치 마지막 화면에서 **Launch GAssetVault now**를 선택하거나 시작 메뉴에서 **GAssetVault**를 실행하세요. 브라우저가 열리지 않으면 [웹 UI](http://127.0.0.1:7878)에 접속하세요.
4. 브라우저를 닫아도 서버는 계속 실행됩니다. 종료하려면 작업 표시줄의 트레이 아이콘 메뉴에서 **종료**를 선택하세요.

기본 경로에 설치했다면 PowerShell에서 아래 명령으로도 실행할 수 있습니다.

```powershell
& "$env:LOCALAPPDATA\Programs\GAssetVault\GAssetVault.exe"
```

업데이트하려면 트레이와 MCP를 종료한 뒤 새 설치 프로그램을 실행하세요. 제거하려면 Windows **설정 → 앱 → 설치된 앱**에서 GAssetVault를 선택하세요. 기본 사용자 데이터 폴더는 `%USERPROFILE%\.gasset_vault`입니다.

### 1. 개발용 소스 설치

64비트 Python 3.11 이상을 준비한 뒤 프로젝트 루트에서 PowerShell로 실행하세요.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 2. 실행 모드
- **시스템 트레이 + 백그라운드 웹 UI (권장):**
  ```powershell
  .\.venv\Scripts\gasset-vault.exe tray --open
  ```
  - Windows에서 콘솔 창 없이 실행하려면 [scripts/start_tray.vbs](scripts/start_tray.vbs)를 더블클릭하세요.
  - 웹 UI 탭: **에셋 탐색 (`#browse`)** · **캐시 관리 (`#cache`)** · **설정 및 정보 (`#settings`)**
- **HTTP 서버 포그라운드 실행:** `.\.venv\Scripts\gasset-vault.exe serve`
- **MCP 서버 실행 (stdio):** `.\.venv\Scripts\gasset-vault.exe mcp`

### 3. 주요 CLI 명령

소스 설치 후에는 PowerShell에서 `.\.venv\Scripts\Activate.ps1`로 가상환경을 활성화하세요. 설치 프로그램을 사용했다면 아래 명령의 `gasset-vault` 부분을 `& "$env:LOCALAPPDATA\Programs\GAssetVault\gasset-vault-cli.exe"`로 바꾸세요.

```powershell
gasset-vault ingest <폴더_또는_zip_또는_unitypackage>
gasset-vault pack migrate --rebuild      # ~100 MiB Storage Pack 생성
gasset-vault pack verify --sample 200    # SHA-256 무결성 검증
gasset-vault cache status                # 캐시 히트율·팩 현황
gasset-vault sync push                   # 설정된 저장소(local/rclone/api)로 동기화
gasset-vault sync pull-index             # 저장소에서 index/vault.db 내려받기
```

### 4. Windows 인스톨러 빌드
```powershell
.\build_installer.bat
```
- `GAssetVault.spec`으로 `dist\GAssetVault\` (`GAssetVault.exe` 트레이 앱 + `gasset-vault-cli.exe` CLI/MCP 앱)을 생성하고, Inno Setup 6이 설치되어 있으면 `dist\GAssetVault-Setup-0.0.3.exe`까지 자동 생성합니다.
- [통합 배포 워크플로](.github/workflows/release.yml)는 수동 실행 시 검증용 패키지를 생성합니다. `__version__`과 일치하는 태그(예: `v0.0.3`)를 푸시하면 Windows와 Linux 빌드, 설치 및 교차 공유 검증 후 함께 게시합니다.

---

## 문서 및 완료 현황
- [docs/development_plan.md](docs/development_plan.md) — 전체 아키텍처 및 로드맵 (🟡 부분 완료)
- [docs/pack_storage_and_cache_plan.md](docs/pack_storage_and_cache_plan.md) — ~100 MiB Storage Pack & 캐시 전략 (✅ 완료)
- [docs/ui_tray_and_local_storage_plan.md](docs/ui_tray_and_local_storage_plan.md) — 경량 웹 UI · 시스템 트레이 · 로컬 HDD 저장소 (✅ 완료)
- [docs/2026-12-20_linux_distribution_plan_working.md](docs/2026-12-20_linux_distribution_plan_working.md) — 리눅스 설치 패키지 · 자동 실행 · Windows/Linux 에셋 공유 (구현 완료, 실환경 검증 중)
