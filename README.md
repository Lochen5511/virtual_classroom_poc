# 國小虛擬教室孿生平台｜班級經營文字演練PoC

由一台電腦執行伺服器，其他人用瀏覽器連到同一個網址即可進入；所有演練紀錄集中留在該伺服器的SQLite。六名合成學生分為甲、乙兩組，演練校園節水活動的轉場、小組合作與收整，尚未以真實班級資料校準。

本版有兩種明示模式：設定`AIKEY`時為**AI連線模式**，由後端呼叫模型產生解讀、學生對話與回饋草稿；沒有金鑰或設`POC_AI=off`時為**合成示範模式**，使用固定規則與示範句。畫面上方會標示目前模式，不會把示範結果冒充AI。

## 快速啟動(推薦一鍵腳本)

1. 開啟`accounts.local.txt`，抄下要給試用者的帳號與密碼(內容見下一節)。
2. 本機測試可跳過，直接用預設值；要讓其他網路連入請改用下一節的一鍵隧道腳本，或自行修改`start-public.ps1`頂端變數。
3. 在專案資料夾執行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\start-public.ps1
   ```
   也可直接在檔案上按右鍵選「使用PowerShell執行」。終端機要保持開啟，關掉伺服器就停止服務。
4. 瀏覽器開啟終端機顯示的網址，輸入帳號密碼登入。要讓別人連入時，把同一個網址與各自的帳號密碼發給他們；系統沒有開放公開註冊。

目前`start-public.ps1`的預設值：`$publicHost = "localhost"`、`$publicScheme = "http"`、`$listenHost = "127.0.0.1"`、`$certPath`與`$keyPath`空白、`$port = 8000`。對外連線至少要改`$publicHost`與`$publicScheme`。

## 一鍵取得對外連結(其他人從其他網路連入)

在專案資料夾執行：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-tunnel.ps1
```

腳本會檢查8000端口、啟動本機已安裝的cloudflared快速隧道、擷取`https://*.trycloudflare.com`對外網址、把網域寫入`start-public.ps1`的`$publicHost`與`$publicScheme`，然後啟動伺服器。畫面會顯示對外網址；把這個網址(不含`:8000`)和`accounts.local.txt`裡的帳號密碼發給別人即可。

- 保持視窗開啟；按`Ctrl+C`會同時關閉伺服器與隧道。
- 伺服器仍只監聽`127.0.0.1`，HTTPS由隧道提供，不需要路由器端口轉發，也不用自己準備憑證。
- 臨時網址每次啟動都會更換，重跑後要重新改發連結；腳本會提示。
- 需要cloudflared(`C:\Program Files (x86)\cloudflared\cloudflared.exe`或已在PATH)；也可用`-CloudflaredPath`指定其他路徑。
- 要固定網址則改用Cloudflare具名隧道與DNS設定，再手動填`$publicHost`，不在此腳本自動化範圍。

## 帳號與密碼(accounts.local.txt)

這個檔案是帳號來源，格式為「帳號 角色 班群 密碼」，以空白分隔：

```
instructor instructor demo 你的密碼
alice trainee demo 你的密碼
```

- 角色只能是`trainee`(師資生)或`instructor`(師培教師)；`demo`是班群名稱，不同班群的紀錄互相隔離。
- 手動新增一行或更改密碼後，**重啟伺服器即生效**；更改密碼會讓該帳號原本的登入失效。
- `#`開頭的列是註解，不會讀取。
- 檔案已限制為目前使用者可讀寫、SYSTEM完全控制，內含明文密碼，請勿分享或上傳。用記事本編輯時請存成UTF-8；帶BOM也可讀取。
- 臨時維護仍可用`py -3.12 server.py add-user alice trainee demo`、`py -3.12 server.py list-users`、`py -3.12 server.py reset-password alice`，但重啟後一律以`accounts.local.txt`內容為準。目前四個帳號為`instructor`、`outside`、`trainee`、`trainee2`，密碼都在檔案內，不再於啟動時印出隨機密碼。

## 對外連線(HTTPS)

紀錄只留在你這台電腦，其他人不需要安裝任何東西。公網傳送密碼必須用HTTPS，二選一：

- **反向代理或隧道(建議)**：例如Cloudflare Tunnel或自有網域的反向代理，對外提供HTTPS，內部轉到本機`http://127.0.0.1:8000`。在`start-public.ps1`把`$publicHost`改成對外網域、`$publicScheme`改成`https`，`$listenHost`維持`127.0.0.1`即可，不必開路由器端口。
- **程式直接提供TLS**：自行取得憑證，在`start-public.ps1`設`$listenHost = "0.0.0.0"`，並填入`$certPath`與`$keyPath`，`$publicScheme = "https"`、`$publicHost`填對外網域。防火牆與路由器端口轉發需自行處理。

若不用一鍵腳本，手動啟動的對應環境變數為`POC_HOST`、`POC_PUBLIC_HOST`、`POC_PUBLIC_SCHEME`、`POC_CERT`、`POC_KEY`。程式會依設定為cookie加上`Secure`，並核對寫入請求的Origin。

## 部署到Render.com(HTTPS連結)

專案已附`render.yaml`，會建立Python服務、`/healthz`健康檢查、1GB持久磁碟與`/var/data/classroom.sqlite3`。Render終止HTTPS，對外網址可直接給受邀者；登入仍須帳號密碼。

1. 建立git儲存庫並推到GitHub。`.env`、`accounts.local.txt`與`data/`已被`.gitignore`排除，不會上傳。
2. 在Render.com選擇New → Blueprint，連接該儲存庫；Render會讀取`render.yaml`。
3. 在環境變數設定兩個秘密值：
   - `AIKEY`：模型金鑰。留空則部署後為合成示範模式。
   - `POC_ACCOUNTS_JSON`：邀請帳號陣列，例如
     ```json
     [{"name":"trainee","role":"trainee","cohort":"demo","password":"自行設定"}]
     ```
     角色只能是`trainee`或`instructor`；不同`cohort`的紀錄互相隔離。
4. 部署完成後開啟Render提供的`https://<服務名稱>.onrender.com`，確認畫面顯示正確模式，再用上述帳號登入。
5. 之後在Render修改環境變數會重新部署；已提交紀錄應留在持久磁碟。

注意：

- 免費方案沒有持久磁碟，重新部署或重新啟動可能重置SQLite；`render.yaml`預設使用付費`starter`方案。
- 本機或用隧道時的`accounts.local.txt`不會出現在Render；Render以`POC_ACCOUNTS_JSON`為帳號來源。兩者都沒有時，服務會直接啟動失敗，不會產生或顯示隨機示範密碼。
- 目前只在模擬Render環境驗證健康檢查、模式端點、環境變數帳號登入與SQLite建立，尚未從這個環境實際建立Render服務。實際部署後仍須驗證重啟後紀錄保留、備份還原、HTTPS與對外負載。

## 本機手動啟動

不用一鍵腳本時，在專案資料夾執行：

```powershell
py -3.12 server.py 8000
```

然後開啟`http://127.0.0.1:8000`。Python 3.12即可，無需安裝第三方套件；更換連接埠就改最後的數字。伺服器預設只綁定`127.0.0.1`，要監聽所有介面才設`POC_HOST=0.0.0.0`。

## AI連線模式(選用)

在專案資料夾建立`.env`，填入後端金鑰：

```text
AIKEY=你的金鑰
```

重新啟動伺服器，終端機會顯示`AI模式：AI（openai/gpt-4o-mini）`，畫面也會標示「AI連線模式」。沒有`AIKEY`時顯示「合成示範模式」，所有互動使用固定規則。`.env`已被`.gitignore`排除，不要提交、貼到對話或放進前端。

| 變數 | 用途 | 預設 |
| --- | --- | --- |
| `AIKEY` | 啟用AI模式的後端金鑰 | 無 |
| `POC_AI` | 設`off`強制示範模式 | 未設定 |
| `AI_PROVIDER` | `openai`、`anthropic`或`gemini` | 依金鑰前綴推斷 |
| `AI_MODEL` | 模型識別 | `gpt-4o-mini`(OpenAI相容) |
| `AI_BASE_URL` | 自訂端點；OpenAI相容服務填到`/v1` | 各供應者官方端點 |
| `AI_TIMEOUT` | 單次請求秒數 | 6 |
| `AI_ATTEMPTS` | 每個輸出最多嘗試次數 | 1 |
| `AI_TURN_BUDGET` | 整回合模型等待上限 | 18 |

模型只回傳受限欄位；伺服器會驗證格式、長度與引用，失敗或逾時時回退固定規則，並在學生訊息或回饋標示「示範替補」或「AI解讀失敗」。回看不會呼叫模型。模型呼叫在資料庫交易外等待，不會長時間鎖住資料庫。呼叫紀錄寫入`model_calls`，不含金鑰。可用`GET /api/mode`查看目前模式；`GET /healthz`供部署平台檢查。

目前只用真實金鑰執行過一次最小語意解讀呼叫，尚未跑完整24回合真實AI演練；費用、延遲與品質仍需實測。

## 紀錄位置與備份

所有演練、回饋草稿與教師評閱都存在`data/classroom.sqlite3`，重啟後仍保留。備份前請先停止伺服器，再複製該檔案。新演練的保留天數與同時保留筆數可在教師介面設定；30天是設計假設，不是使用者指定需求。

## 操作

- **師資生**：建立SC-01演練並開始，可向全班、公開對指定學生或私下提醒指定學生。送出或觀察成功後增加30秒。24回合後自動結束，也可提前結束；打字或服務等待不計入扣分。
- **回看與反思**：展開時間線檢視已提交對話、可見範圍及事件狀態。結束後可產生四領域回饋草稿(AI模式標示AI草稿，示範模式標示示範規則)、點回自己的原話、選填問卷、匯出JSON或同起點重練。
- **師培教師**：檢視同班群演練，對已完成紀錄儲存獨立質性評閱。可編輯合成角色、核可發布新版、設定新演練保留天數與同時保留筆數、匯出班群紀錄。
- **範例發言**：全班「請先寫下點子，每組兩項節水做法及理由。」小組討論期間可試「請S03先說完，再請S01補充。」收整時可試「我知道你們還沒說完，先記下剩下的想法，稍後再補充。」

## 目前已驗證與尚未驗證

已實際執行：

- 九組HTTP整合測試全部通過：`py -3.12 -m unittest -v`。
- AI模式以本機假模型端點驗證：模式端點、AI學生來源、AI回饋來源、無效輸出回退、`POC_AI=off`示範模式，以及提交因競爭失敗時仍保留模型用量；回應與匯出不含測試金鑰。
- 模擬Render環境缺少`POC_ACCOUNTS_JSON`且無帳號檔時，啟動直接失敗且不輸出隨機密碼。
- 用實際`.env`啟動偵測到`mode: AI`、`provider: openai`、`model: gpt-4o-mini`，`/api/mode`未外洩金鑰；真實金鑰執行一次最小語意解讀呼叫成功。
- 模擬Render環境：`/healthz`回200、`/api/mode`可讀、`POC_ACCOUNTS_JSON`帳號登入回200、SQLite在指定路徑建立。
- 用`accounts.local.txt`的密碼登入成功；手動新增帳號後重啟可登入。
- `POC_HOST=0.0.0.0`綁定、帳號管理指令、惡意Origin回403、公網網域Origin回201、Secure cookie、連續10次登入失敗回429。
- 自簽憑證的HTTPS握手與登入成功；演練寫入本機同一份SQLite。
- `start-tunnel.ps1`以假隧道與真實cloudflared都成功取得網址並寫入變數；從外部HTTPS未登入回401、用帳號檔密碼登入回200且cookie含`Secure`；端口佔用與找不到cloudflared都有明確錯誤。

尚未驗證，不能視為正式上線：

- Render.com實際部署、持久磁碟重啟後保留、備份還原、對外HTTPS負載與容量。
- 完整24回合真實AI演練、角色品質、回饋引用支持程度、延遲、成本與替補率。
- 正式憑證、公開網域DNS、防火牆與路由器端口轉發。
- 瀏覽器實際操作與200%縮放、正式認證元件、成本與備份還原門檻。
- 回饋語意、引文支持程度與教育判斷仍需人工審閱；系統不輸出總分或排名。

目前的登入是標準函式庫scrypt加伺服器工作階段，僅供PoC示範，不是正式維護中的認證元件。不要用沒有HTTPS的公網連線傳送密碼。

## 測試與文件

執行`py -3.12 -m unittest -v`可重現九組HTTP整合測試。需求、設計、任務與驗證紀錄分別見`spec.md`、`plan.md`、`task.md`、`test.md`，實作與限制見`IMPLEMENTATION.md`。環境變數範例見`.env.example`，Render設定見`render.yaml`。
