# csarc-skypiea

研究筆記協作的工具層：把蒐集來的文件（散落在大地上的城邦）整理成特定主題的研究（空島）。

> There are men dwelling on islands which the air flows round, near the mainland. In sight, in hearing, and in wisdom they surpass us as far as air surpasses water in purity, and they see the sun, the moon, and the stars as they truly are. There the stones are pure, not corroded like ours; our emeralds and jaspers are but fragments of them.
>
> — adapted from Plato, *Phaedo* 110d–111c (after Jowett)

授權：[Apache-2.0](LICENSE)。

## 設定與使用

程式還在開發，目前可以讀設定、查看工作區，以及操作本機 store。

設定檔放在 repo 外，預設是 `~/.config/csarc-skypiea/config.toml`；用環境變數 `CSARC_SKYPIEA_CONFIG` 或 `--config` 可以換路徑。格式見 [config-toml](docs/adr/config-toml.md)，範例見 [tests/fixtures/config.toml](tests/fixtures/config.toml)。設定有錯時，一次列出全部錯誤和位置：一般錯誤標 TOML 鍵路徑，語法錯誤標行號和欄號。

```bash
csarc-skypiea workspace
csarc-skypiea --workspace team workspace
csarc-skypiea store put paper.pdf --level personal
csarc-skypiea store verify sha256:<hex>
```

- 每個指令輸出的第一行都是 `workspace: <名稱>`。沒給 `--workspace` 時用 `default_workspace`。
- 本機 store 把檔案放在 `<path>/blobs/sha256/<前兩碼>/<雜湊>`，寫入後設為唯讀、不再修改；雜湊不符就拒絕寫入。
- 衍生檔放在 `<path>/derived/<來源雜湊>/<種類>/`，`provenance.json` 記錄產生的工具和版本。
- 等級超過 store `max_level` 的檔案不寫入；沒標等級的檔案當成工作區的最高等級。
- `store put` 只寫到 `primary = true` 的 store。`kind = "s3"` 的 store 還不能用。

- 文件地圖與 ADR 索引：[docs/README.md](docs/README.md)
- 命名與架構：[docs/adr/csarc-skypiea-naming-and-architecture.md](docs/adr/csarc-skypiea-naming-and-architecture.md)
- 架構圖：[docs/assets/architecture-workspaces-and-repos.png](docs/assets/architecture-workspaces-and-repos.png)
