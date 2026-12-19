# GAssetVault

Game Asset 관리용 독립형(Standalone) 에셋 볼트 & AI 레벨 디자인 연동 서버 (`Google Drive` · `rclone` · `로컬 HDD/NAS` 지원).

---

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

## 빠른 시작 (사람용)

### 1. 설치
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
build_installer.bat
```
- `GAssetVault.spec`으로 `dist\GAssetVault\` (`GAssetVault.exe` 트레이 앱 + `gasset-vault-cli.exe` CLI/MCP 앱)을 생성하고, Inno Setup 6이 설치되어 있으면 `dist\GAssetVault-Setup-0.1.0.exe`까지 자동 생성합니다.
- `v*` 태그 푸시 시 [.github/workflows/release-windows.yml](.github/workflows/release-windows.yml)이 자동으로 빌드·릴리스합니다.

---

## 문서 및 완료 현황
- [docs/development_plan.md](docs/development_plan.md) — 전체 아키텍처 및 로드맵 (🟡 부분 완료)
- [docs/pack_storage_and_cache_plan.md](docs/pack_storage_and_cache_plan.md) — ~100 MiB Storage Pack & 캐시 전략 (✅ 완료)
- [docs/ui_tray_and_local_storage_plan.md](docs/ui_tray_and_local_storage_plan.md) — 경량 웹 UI · 시스템 트레이 · 로컬 HDD 저장소 (✅ 완료)
