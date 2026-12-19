# GAssetVault 리눅스 배포 및 엔진 간 에셋 공유 개발 계획서

**상태** 구현 완료 · 교차 OS 및 데스크톱 검증 진행 중

**작성일** 2026-12-20

**관련 문서** [전체 개발 계획](development_plan.md) · [Storage Pack과 캐시](pack_storage_and_cache_plan.md) · [웹 UI와 로컬 저장소](ui_tray_and_local_storage_plan.md)

## 구현 및 검증 기록

- 2026-12-20 Ubuntu 24.04 x86_64에서 Python 3.12로 0.0.3을 빌드했다. 테스트 21개와 번들 CLI, 웹 UI, HTTP 상태 조회, MCP 초기화 및 도구 목록 확인에 성공했다.
- [사용자 설치 테스트](../scripts/linux/check_install.sh)에서 한글과 공백이 있는 임시 홈에 설치한 뒤 모의 이전 버전에서 업데이트, 재설치, 잘못된 실행 파일 거부, 모의 서비스 재시작 실패 시 이전 버전 복구, 설정 보존 및 제거를 확인했다. deb는 격리된 dpkg 루트에서 fakeroot로 설치·제거·재설치했고 추출본의 실행을 검증했다. 임시 systemd 사용자 서비스에서 번들의 상태 응답도 확인했다.
- [공유 검증](../scripts/check_sharing.py)으로 Linux의 서로 분리된 두 볼트 사이에서 팩 다운로드와 캐시 재사용, 네 프로필의 GLB 해시와 배율, PBR 텍스처 의존성 복사를 확인했다. Godot 4.4.1에서 GLB 메시를 헤드리스로 로드했다.
- 로컬 재현 시 빌드 가상환경을 활성화하고 빈 임시 공유 폴더에 대해 `python scripts/check_sharing.py publish <폴더>`, `python scripts/check_sharing.py consume <폴더>` 순으로 실행한다. `GODOT`에 Godot 4 실행 파일의 절대 경로를 지정하면 실제 GLB 로딩도 검사한다.
- [통합 CI](../.github/workflows/release.yml)에 Windows와 Linux 간 양방향 팩 교환, 두 Ubuntu 버전의 설치와 업그레이드 검증을 추가했다. 실제 워크플로 실행, GNOME/KDE 로그인과 트레이, 물리 NAS와 Google Drive, Unity·Unreal·Bevy 편집기 검증은 남아 있다. 검증 완료 전까지 문서 상태는 `working`으로 둔다.

## 1. 목표와 지원 범위

리눅스 사용자가 Python 개발 환경을 준비하지 않고 GAssetVault를 설치해 웹에서 에셋을 검색하고 게임 프로젝트로 가져올 수 있도록 한다. Windows와 Linux에서 같은 버전의 앱을 배포하고, 한쪽에서 등록한 에셋을 다른 쪽에서 사용할 수 있게 한다.

| 구분 | 첫 릴리스 제안 |
|---|---|
| 기준 환경 | Ubuntu 22.04와 24.04 LTS, x86_64. 22.04에서 빌드하고 두 환경에서 실행 검증 |
| 설치 방식 | 사용자별 설치용 tar.gz, 시스템 설치용 deb, 압축 해제 후 직접 실행 |
| 기본 실행 | 로컬 웹 서버와 브라우저. 기본 주소는 `http://127.0.0.1:7878` |
| 선택 기능 | systemd 사용자 서비스, 데스크톱 바로가기, 트레이, Blender 변환, rclone 동기화 |
| 공유 방식 | 등록 담당 PC 한 대가 팩과 인덱스를 게시하고 다른 PC가 인덱스와 필요한 팩을 내려받음 |
| 후속 과제 | ARM64, AppImage, Flatpak, 다중 작성자 병합, Godot 전용 프로필 |

각 PC에서 서버를 실행한다. `POST /import`의 `target_dir`은 서버가 실행되는 PC의 경로이며, 서버는 선택한 파일을 프로젝트에 복사한다. 프로젝트 간 실시간 변경 전파와 외부 네트워크에 대한 서버 공개는 이번 범위에서 제외한다.

## 2. 구현 전 조사 결과

- Ubuntu 24.04 x86_64와 64비트 Python 3.12에서 기존 테스트 15개가 통과했다. 기본 32비트 Python 환경에서는 NumPy 설치에 실패했다.
- [기존 spec](../GAssetVault.spec)으로 약 287 MiB의 디렉터리형 번들을 생성했다. 소스판과 번들 CLI 모두 디스플레이 없이 `serve`를 실행해 `/health`와 웹 UI 응답을 확인했다.
- [Windows 빌드](../build_installer.bat)는 PyInstaller 결과물을 Inno Setup으로 설치한다. 공통 spec과 두 진입점을 재사용하고 설치 단계는 OS별로 분리한다.
- 설치 및 업데이트, Ubuntu 22.04 호환성, 실제 데스크톱 트레이, Google Drive 인증과 양방향 OS 호환성은 아직 검증하지 않았다.

## 3. 구현 순서와 완료 기준

### 1단계 · 버전 통일 및 Linux 빌드

- [x] 현재 `__version__`(0.0.3)을 기준으로 Hatch의 동적 버전 설정을 적용한다. `pyproject.toml`(0.0.2), 버전 조회 스크립트와 설치 스크립트의 서로 다른 기본값을 정리한다. 버전 조회 실패나 태그 불일치 시 배포를 중단한다.
- [x] 루트에 `build_linux.sh`를 추가한다. 아키텍처와 Python 비트 수를 확인하고 전용 가상환경 생성, 빌드 및 테스트 의존성 설치, pytest, PyInstaller 실행, 압축 순으로 처리한다. 빌드 기준 Python은 3.12로 정한다.
- [x] `dist/GAssetVault/`에 `GAssetVault`, `gasset-vault-cli`, `_internal/`을 함께 보존한다. 웹 HTML과 Blender 스크립트 포함 여부를 검사한다.
- [x] 임시 홈과 데이터 디렉터리에서 번들 검증을 자동화한다. 서버 종료와 임시 파일 정리는 실패 시에도 수행한다.

**완료 기준** 깨끗한 체크아웃에서 `./build_linux.sh` 한 번으로 tar.gz를 생성한다. 별도 Python 패키지 설치 없이 압축을 풀고 저장소 밖에서 CLI 도움말, 웹 UI, 상태 조회, MCP 초기화와 도구 목록 조회가 성공한다.

### 2단계 · 사용자 설치, 업데이트 및 제거

- [x] `scripts/linux/install.sh`와 `uninstall.sh`를 tar.gz에 포함한다. 일반 사용자 권한으로 실행하며 기존 설치 방식과 충돌하는 경로를 먼저 확인한다.
- [x] 버전별 디렉터리에 설치하고 실행 검증 후 `current` 링크를 전환한다. 업데이트가 실패하면 이전 링크와 서비스 상태를 복구한다.
- [x] 제거 시 설치 도구가 만든 파일과 링크만 정리한다. 사용자 설정, 인덱스, 원본, 캐시, 인증 정보와 외부 저장소는 보존한다.

| 용도 | 사용자 설치 | deb 설치 |
|---|---|---|
| 번들 | `~/.local/opt/gasset-vault/<version>/` | `/opt/gasset-vault/` |
| CLI 명령 | `~/.local/bin/gasset-vault` | `/usr/bin/gasset-vault` |
| 사용자 데이터 | `~/.gasset_vault/` | 동일 |
| 사용자 서비스 | `~/.config/systemd/user/gasset-vault.service` | `/usr/lib/systemd/user/gasset-vault.service` |

두 설치 방식 모두 `GASSET_VAULT_DATA_DIR` 재지정을 지원한다. 사용자 PATH에 실행 경로가 없으면 절대 경로와 설정 방법을 출력한다.

**완료 기준** 공백과 한글이 있는 경로에서 신규 설치, 재설치, 업데이트, 실패 복구, 제거를 시험한다. 제거 후 재설치해 기존 설정과 에셋을 다시 조회한다.

### 3단계 · 로그인 자동 실행 및 데스크톱 통합

- [x] `scripts/linux/gasset-vault.service`에서 CLI의 `serve`를 실행한다. 자동 시작은 사용자가 `systemctl --user enable --now gasset-vault.service`로 선택한다. systemd가 없는 환경에서는 직접 실행을 지원한다.
- [x] `gasset-vault.desktop`과 실행 스크립트를 추가한다. 설정된 주소의 상태를 확인하고 기존 서버가 있으면 브라우저만 연다. 포트를 다른 앱이 사용 중이면 충돌을 안내한다.
- [x] 웹 UI의 Windows 전용 경로와 MCP 명령 예시를 OS와 설치 방식에 맞춘다. 서버에서 파일 선택 창을 열 수 없으면 경로 직접 입력 방법을 표시한다.
- [ ] GNOME과 KDE에서 Wayland 및 X11의 트레이 표시, 메뉴, 종료를 확인한다. 지원이 제한된 조합은 문서에 기록하고 기본 웹 실행 경로를 유지한다.

**완료 기준** 로그인 후 서버가 한 번만 시작되고 바로가기를 반복 실행해도 중복 서버가 생기지 않는다. 디스플레이가 없는 환경에서도 CLI, 웹 서버와 MCP가 작동한다.

### 4단계 · Debian 패키지

- [x] `scripts/linux/build_deb.sh`에서 1단계 번들을 재사용해 amd64 패키지를 만든다. 패키지 메타데이터, 실제 필요한 공유 라이브러리 의존성, CLI 링크, 서비스와 바로가기를 포함한다.
- [x] 설치 과정에서 root 권한으로 사용자 서버를 실행하거나 홈 디렉터리에 데이터를 만들지 않는다. 사용자 설치판에서 전환하는 절차를 문서화한다.

**완료 기준** 두 대상 Ubuntu 환경에서 로컬 deb 설치, 이전 버전에서 업그레이드, 제거, 재설치를 검증한다. 일반 사용자로 서버를 실행하고 사용자별 데이터가 분리되는지 확인한다.

### 5단계 · GitHub Actions와 릴리스

- [x] [Windows 워크플로](../.github/workflows/release.yml)의 빌드와 게시를 분리한다. Linux 빌드를 추가하고 공통 게시 작업이 양쪽 결과물을 모아 동일 태그에 한 번만 게시하도록 구성한다.
- [x] 수동 실행은 검증용 아티팩트를 생성한다. 버전 태그는 두 OS의 테스트와 패키지 검증이 모두 성공한 뒤 게시한다. 게시 권한은 게시 작업에만 부여한다.
- [x] 파일별 SHA-256 체크섬과 설치·업데이트·제거 안내를 제공한다. 릴리스 노트에 검증한 OS, 선택 의존성, 알려진 제약을 명시한다.

**예상 배포 파일**

```text
GAssetVault-Setup-<version>.exe
GAssetVault-<version>-linux-x86_64.tar.gz
gasset-vault_<version>_amd64.deb
SHA256SUMS
```

**완료 기준** 수동 실행에서 세 패키지의 버전과 체크섬을 확인한다. 한쪽 빌드 실패 시 부분 릴리스가 생성되지 않아야 한다. 첫 정식 태그 발행 전 6단계 검증을 마친다.

### 6단계 · Windows와 Linux 간 에셋 공유 검증

1. 실제 사용자 데이터와 분리된 테스트 저장소와 PC별 데이터 디렉터리를 만든다. 한글, 공백, 중첩 폴더, 텍스처 의존성이 있는 샘플을 준비한다.
2. Windows에서 `ingest → pack build → sync push`를 실행한다. Linux에서는 빈 인덱스로 `sync pull-index → search → POST /import`를 수행한다.
3. 원본 PC의 파일 경로에 접근할 수 없는 상태에서 첫 요청이 공유 팩을 가져오는지 확인한다. 두 번째 요청에서는 캐시를 사용하고, 같은 형식의 추출 결과는 원본 해시와 비교한다.
4. 별도 저장소에서 등록 PC와 소비 PC의 OS를 바꿔 반복한다. 경로 구분자, 드라이브 문자, 대소문자 충돌, 절대 경로 잔존 여부를 확인한다.
5. `generic`으로 Godot 프로젝트에 GLB를 가져와 실제 로딩을 확인한다. Bevy, Unity, Unreal 프로필은 파일 선택, 의존성 복사와 스케일 힌트를 검증한다. 실제 에디터에서 확인한 범위를 따로 기록한다.

**인덱스 보호** [pull-index](../src/gasset_vault/index_sync.py)는 세션 잠금과 SHA-256, SQLite 무결성 및 외래 키 검사를 사용한다. 기존 DB를 백업하고 SQLite 백업 API로 교체한다. 공유 팩과 인덱스 게시자는 한 대로 제한해 안내한다.

**완료 기준** 마운트한 NAS 또는 공유 폴더를 이용해 두 방향 모두 검색과 가져오기에 성공한다. 손상된 인덱스나 연결 끊김으로 기존 데이터가 유실되지 않는다. rclone과 Google Drive OAuth는 별도 검증 결과를 기록한다. `pull-index`는 local과 rclone을 지원하며 OAuth 단독 요청은 오류로 안내한다.

## 4. 검증 및 출시 판단

| 검증 장소 | 필수 확인 항목 |
|---|---|
| 변경별 자동 테스트 | 기존 테스트 전체, 경로 호환성, 인덱스 복구, 버전 일치 |
| Linux 패키지 테스트 | 두 Ubuntu 버전에서 번들 실행, HTTP·MCP, 설치·업데이트·제거, 데이터 보존 |
| Windows 회귀 테스트 | 설치 프로그램 생성, 기존 CLI와 웹 UI, 공유 팩 읽기 |
| 실제 사용 환경 | 로그인 자동 실행, NAS 양방향 공유, Godot 로딩, 선택 기능별 동작 기록 |

1~2단계 후 내부 테스트용 압축판을 제공하고, 3~5단계 후 설치 후보판을 만든다. 6단계에서 데이터 유실이나 경로 오류가 발견되면 수정 후 다시 검증한다. 트레이와 클라우드 등 선택 기능은 검증한 환경과 제한 사항을 README에 명시한다.
