# OpenMetadata Milvus 커넥터

[English](README.md) · [설정](docs/configuration.md) · [구조와 예외 처리](docs/architecture.md) · [검증 기록](docs/validation.md) · [Apache 2.0](LICENSE)

Milvus 컬렉션의 필드·인덱스·함수·별칭을 OpenMetadata에 등록하는 독립 Python 커넥터입니다. CLI로 실행하거나 OpenMetadata의 `CustomDatabase` 소스로 사용할 수 있습니다. Milvus에서는 메타데이터만 읽습니다. 행과 벡터 값 조회, 유사도 검색, 컬렉션 로드 작업은 수행하지 않습니다.

[Milvus 메타데이터 수집 가이드](docs/ingest-milvus-into-openmetadata.md) · [필드 매핑](docs/milvus-metadata-mapping.md)

| Milvus | OpenMetadata |
| --- | --- |
| Database | Database → 가상 스키마 `default` |
| Collection | Table |
| Field | Column |
| Vector dimension, index, metric | Table → `milvusDefinition` |

## PyPI에서 0.2.2 설치 또는 업그레이드

Python 3.11 또는 3.12 가상 환경을 활성화한 뒤 다음 명령을 실행합니다.

~~~powershell
python -m pip install --upgrade openmetadata-milvus-connector==0.2.2
om-milvus --help
~~~

0.2.1에서 업그레이드할 때는 사용하지 않는 검색 필터를 빈 문자열로 넘기지 말고 생략하세요. JSON 필터와 계보 레지스트리, 워크플로 YAML에 중복 키가 없는지 확인하세요. 워커에 [예제 실행 스크립트](examples/run_workflow.py)를 복사해 두었다면 패키지와 함께 스크립트도 교체하세요. 실행 스크립트는 `metadata-rest` 싱크의 `config`에 `enable_async_pipeline: false`와 `bulk_sink_batch_size: 1`을 설정해야 동작합니다.

기존 카탈로그에서 검색이나 동기화가 실패하면 [0.2.2 변경 이력](CHANGELOG.md#022---2027-01-02)과 [문제 해결 가이드](docs/troubleshooting.md)를 확인하세요.

## 0.2.0보다 오래된 버전을 사용하는 경우

워크플로를 다시 시작하기 전에 [파이프라인](examples/workflow.yaml)에 `includeTables: true`와 `includeCustomProperties: true`를 설정하세요. 각 필터는 한 곳에서만 정의합니다. `includeTags: false`로 자동 태그 수집을 끌 수 있습니다. 워커에는 서비스의 소스 클래스와 공용 속성 정의를 읽을 권한이 필요합니다.

- **카탈로그 보호** — 서비스 소유권을 확인하고 쓰기 전에 별칭을 예약합니다. 중첩 열의 수동 주석을 확인한 뒤 체크포인트를 갱신합니다. 같은 계보를 여러 번 선언해도 관계는 하나만 만듭니다.
- **삭제와 복구** — CLI 논리 삭제는 기본적으로 꺼져 있습니다. 조회 재시도, DB 가시성 손실, 명시된 빈 필터가 있으면 삭제를 보류합니다. 삭제 응답을 받지 못하면 다음 실행에서 기존 처리 결과를 확인합니다. [UUID 승인과 복구 절차](docs/configuration.md#guarded-soft-deletion)를 참고하세요.
- **연결과 진단** — 사설 CA와 상호 TLS 설정을 검증하고 자산별 오류와 경고를 워크플로에 표시합니다. DB별 작업이 끝나면 전용 HTTP 세션을 닫습니다.
- **대규모 카탈로그** — 삭제 후보 미리보기와 검색 결과 수를 제한합니다. 전체 후보는 `sync --candidate-report review.jsonl`로 내보낼 수 있습니다. 필드별 인덱스와 함수 정보를 묶어 반복 탐색을 줄였습니다.

## 저장소에서 CLI 실행하기

다음은 저장소 루트에서 실행하는 PowerShell 예제입니다. PyPI에서 이미 설치했다면 첫 줄은 건너뛰세요. `pip install .`은 현재 체크아웃한 소스를 설치합니다.

~~~powershell
python -m pip install .
New-Item -ItemType Directory local
Copy-Item examples/connector.yaml local/connector.yaml
~~~

설정 파일에서 `uri`, `catalog.url`, `service`, `instance`를 수정합니다. 예제는 [LoomAtlas](https://github.com/brody-0125/loomatlas)의 2만 행 컬렉션과 BM25 컬렉션을 선택합니다. 다른 데이터를 사용할 때는 `tableFilterPattern`을 바꾸거나 삭제하세요.

`MILVUS_TOKEN`과 `OM_JWT`는 실행 환경에서 주입합니다. 사용자 인증을 쓰려면 `authType`을 `password`로 바꾸고 `MILVUS_USER`, `MILVUS_PASSWORD`를 설정합니다. [개발 환경 예시](docs/configuration.md#local-development)에서 HTTP와 무인증 설정을 확인할 수 있습니다.

~~~powershell
om-milvus --config local/connector.yaml check
om-milvus --config local/connector.yaml init
om-milvus --config local/connector.yaml sync
om-milvus --config local/connector.yaml search --dimension 384 --metric COSINE --algorithm HNSW
~~~

| 명령 | 확인할 내용 |
| --- | --- |
| `check` | DB별 선택 건수와 첫 번째 컬렉션의 상세 조회 결과를 확인합니다. 카탈로그나 상태 파일에 쓰지 않습니다. |
| `init` | 공유 사용자 지정 속성 3개와 서비스를 확인하고 누락된 항목을 등록합니다. 최초 실행에는 해당 권한이 필요합니다. |
| `sync` | 메타데이터를 반영하고 저장한 값을 다시 조회합니다. 실행 결과에 실패 단계와 코드, 재시도·제외·성공 건수가 표시됩니다. |
| `search` | 카탈로그에서 같은 필드와 같은 인덱스가 조건을 모두 만족하는지 확인합니다. |

Milvus의 각 DB 아래에 `default` 스키마를 두고 컬렉션을 테이블로 등록합니다. 테이블의 사용자 지정 속성 `milvusDefinition`에서 구조화한 정의를, `milvusVectors`에서 요약을 확인할 수 있습니다. 예제 검색 결과는 `pattern`입니다. 128차원 `tone`의 IP 조건을 384차원 `pattern`에 섞으면 일치하는 결과가 없습니다.

## 수집 워커에서 실행하기

OpenMetadata 수집 SDK가 있는 워커에 이 패키지를 설치합니다. CLI의 `init`으로 같은 서비스를 준비하고 [워크플로 예제](examples/workflow.yaml)를 `local/workflow.yaml`에 복사합니다. 접속 주소와 쓰기 가능한 영구 상태 경로를 지정한 뒤 실행합니다.

~~~sh
python examples/run_workflow.py local/workflow.yaml
~~~

`metadata-rest`는 동기 처리와 배치 크기 1을 유지합니다. 프레임워크의 삭제 및 메타데이터 덮어쓰기는 모두 꺼야 합니다. 같은 서비스에 여러 워커가 동시에 쓰지 않도록 운영하세요. SQLite 파일 잠금의 적용 범위는 같은 호스트에서 동일한 파일을 사용하는 실행입니다.

## 실패와 복구

필수 상세 조회가 불완전하면 해당 테이블의 마지막 확인값을 유지합니다. 이름이 같아도 컬렉션 ID가 다르면 갱신을 중단합니다. 수동 설명이나 태그가 있는 필드가 재생성된 경우에는 기존 정보를 새 필드로 옮기기 전에 운영자 확인이 필요합니다. 자동 삭제는 기본으로 꺼져 있습니다. CLI의 [삭제 조건](docs/configuration.md#guarded-soft-deletion)과 [상태 복구 절차](docs/architecture.md#recovery)를 확인하세요.

OpenMetadata 2.1.2와 2.0.5에 각각 대응하는 수집 SDK를 설치하고 PyMilvus 2.6.19로 Milvus 단독 서버 2.6.17과 2.5.27에 연결해 네 조합을 확인했습니다. [검증 기록](docs/validation.md)은 리팩터링 전의 장시간 시험과 이후 기능 확인을 구분합니다.

커넥터에는 [Apache 2.0](LICENSE)을 적용합니다. 직물 디자인을 주제로 독립 합성한 [LoomAtlas](https://github.com/brody-0125/loomatlas)는 별도 저장소에서 CC0 1.0으로 배포합니다.

수집 SDK 2.0.5.1과 2.1.2.0의 회귀 시험을 CI에서 별도로 실행합니다. 기존 워크플로에는
`includeCustomProperties: true`와 `includeTables: true`를 명시하세요.
[워크플로 설정](docs/configuration.md#openmetadata-workflow)과 [실제 서버 통합 시험](docs/integration.md)에서 상세 절차를 확인할 수 있습니다.
