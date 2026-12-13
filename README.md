# Anygit

**Anygit — git anything.**

Anygit gives Git a semantic view of engineering files. `git diff` and `git merge` follow component identity and fields (a resistor value, a footprint, a tolerance), and the bytes you commit stay in the format your tools already write. KiCad identifies a symbol by its `uuid`. LTspice identifies a symbol by its instance name.

Phase 1 implements two open text formats:

| Format | Extension | Adapter |
| --- | --- | --- |
| KiCad schematic | `.kicad_sch` | `kicad_sch` |
| LTspice | `.asc` | `ltspice` |

The [roadmap](docs/DESIGN.md#roadmap) names later formats. Phase 1 implements the two in the table.

## Quickstart

Python 3.11 or newer.

```bash
pip install anygit
cd your-repo
anygit init
```

After upgrading, rerun `anygit init` to replace an old `recursive=binary` setting.

Then use Git as you already do:

```bash
git diff
git merge
```

`anygit init` scans the working tree (it skips `.git`) for known files, writes `.gitattributes`, and sets repository-local Git config with `git config --local`. If the directory is not a Git repository yet, `init` runs `git init` first. Running `init` again updates the same attributes and config.

`git diff` prints a unified diff of the textconv lines. A value change looks like:

```diff
-R12 value=10k
+R12 value=4.7k
```

`anygit diff` prints `R12 value 10k -> 4.7k`. `git diff` does not print that line.

`git merge` in this clone runs the merge driver after `anygit init`. GitHub's merge button never does. A merge on GitHub's servers does not run custom merge drivers. Merge locally, then push.

`anygit init` wires each LTspice sheet by its own path. The sheet is decoded as UTF-16 when it has a UTF-16 BOM or looks like UTF-16 LE, and otherwise as UTF-8, including a UTF-8 BOM. It counts when the text starts with `Version 4` or contains `SYMATTR`. There is no `*.asc` pattern. A PGP `KEYS.asc` stays untouched.

For `kicad_sch` and `ltspice`, `init` sets `merge.anygit-<id>.recursive` to `anygit-virtual-<id>`. The virtual driver command is `anygit merge-driver --virtual-base --format <id> -- %O %A %B %P %L`. An old `recursive` value of `binary` or `anygit-<id>` is replaced, and `init` prints a notice on stderr. A value you set yourself is left alone. Run `anygit init` again in a repository that was initialized earlier. LTspice symbols have no uuids, so a simultaneous rename, move, and attribute edit cannot always be detected.

## What stays in your hands

- Git remains the interface: the `git` CLI, GitHub, GitLab, and VS Code.
- Phase 1 stores the tool's own file bytes. `init` does not install a clean or smudge filter. textconv is read-only and is used for display.
- Anygit reads your files, and it writes a file when Git invokes the merge driver. It does not modify KiCad, LTspice, or any other application, and it does not need a vendor plugin or vendor permission.

## Commands

```text
anygit init [PATH]
anygit textconv FILE
anygit diff FILE_A FILE_B
anygit merge-driver --format FORMAT ANCESTOR CURRENT OTHER PATHNAME
anygit adapters
anygit new-adapter NAME
anygit test-adapter NAME
```

`anygit diff` exits 0 when nothing changed, 1 when there are semantic changes, and 2 on a usage or parse error. `anygit merge-driver` writes the merged file to `CURRENT`. It exits 0 on a clean merge, 1 on a conflict, and 129 on an I/O or `git merge-file` error. Exit 129 leaves the current file unchanged. A text conflict is written with diff3 markers (`<<<<<<< ours`, `||||||| base`, `=======`, `>>>>>>> theirs`). The file does not keep only the `ours` side. A binary file, including UTF-16 text that contains NUL bytes, keeps `ours` and has no markers. `anygit new-adapter` writes a skeleton, a test, and fixtures. `anygit test-adapter` runs conformance and exits non-zero on failure.

Details, the adapter tiers, and the roadmap are in [docs/DESIGN.md](docs/DESIGN.md). Adding a format is described in [CONTRIBUTING.md](CONTRIBUTING.md).

## Legal

Binding project rules are in [LEGAL.md](LEGAL.md). That page is not legal advice.

Product names are descriptive only, as in "supports KiCad files". Anygit does not ship vendor logos. Anygit is not affiliated with, endorsed by, or sponsored by the owners of KiCad, LTspice, or any other product named in this repository.

## License

Apache License 2.0. See [LICENSE](LICENSE).

## 中文

**Anygit — git anything.**

**Anygit — 给任何文件用上 git。**

Anygit 让 Git 按工程语义理解文件。`git diff` 和 `git merge` 跟着元件身份和字段走（阻值、封装、容差），提交进仓库的字节仍是你的工具原本写出的格式。KiCad 用符号的 `uuid` 识别元件。LTspice 用实例名识别元件。

第一阶段实现两种开放文本格式：

| 格式 | 扩展名 | 适配器 |
| --- | --- | --- |
| KiCad 原理图 | `.kicad_sch` | `kicad_sch` |
| LTspice | `.asc` | `ltspice` |

后续格式见[路线图](docs/DESIGN.md#roadmap)。第一阶段实现的是上表这两种。

### 快速开始

需要 Python 3.11 或更高版本。

```bash
pip install anygit
cd your-repo
anygit init
```

升级之后，请再运行一次 `anygit init`，以替换旧的 `recursive=binary` 设置。

然后照常使用 Git：

```bash
git diff
git merge
```

`anygit init` 扫描工作区（跳过 `.git`）中的已知文件，写入 `.gitattributes`，并用 `git config --local` 只设置当前仓库的 Git 配置。目录还不是 Git 仓库时，`init` 会先执行 `git init`。再次运行会更新同一处属性和配置。

`git diff` 打印的是 textconv 文本的统一差异。阻值变化看起来是这样：

```diff
-R12 value=10k
+R12 value=4.7k
```

`anygit diff` 会打印 `R12 value 10k -> 4.7k`。`git diff` 不打印这一行。

在已经运行过 `anygit init` 的克隆里，`git merge` 会调用合并驱动。GitHub 的合并按钮不会。GitHub 服务器上的合并不运行自定义合并驱动。请在本地合并，再推送。

`anygit init` 按路径接入每一份 LTspice 图纸。带 UTF-16 BOM 或看起来像 UTF-16 LE 的文件按 UTF-16 解码，其余按 UTF-8 解码（含 UTF-8 BOM）。文本以 `Version 4` 开头或包含 `SYMATTR` 才算数。不会写入 `*.asc` 通配。PGP 的 `KEYS.asc` 保持不动。

对于 `kicad_sch` 和 `ltspice`，`init` 把 `merge.anygit-<id>.recursive` 设为 `anygit-virtual-<id>`。虚拟驱动的命令是 `anygit merge-driver --virtual-base --format <id> -- %O %A %B %P %L`。旧的 `recursive` 值如果是 `binary` 或 `anygit-<id>`，会被替换，并且 `init` 会在 stderr 上给出提示。你自己设置的其他值会保留。已经初始化过的仓库应再运行一次 `anygit init`。LTspice 符号没有 uuid，因此同时发生的重命名、移动和属性修改不一定总能被识别。

### 仍由你掌握的部分

- Git 仍是你已经在用的界面：`git` 命令行、GitHub、GitLab 和 VS Code。
- 第一阶段保存的是工具自己的文件字节。`init` 不安装 clean 或 smudge 过滤器。textconv 只读，只用于显示差异。
- Anygit 读取你的文件；当 Git 调用合并驱动时，它才写回文件。它不修改 KiCad、LTspice 或任何其他应用程序，也不需要厂商插件或厂商许可。

### 命令

```text
anygit init [PATH]
anygit textconv FILE
anygit diff FILE_A FILE_B
anygit merge-driver --format FORMAT ANCESTOR CURRENT OTHER PATHNAME
anygit adapters
anygit new-adapter NAME
anygit test-adapter NAME
```

`anygit diff` 在没有变化时退出码为 0，有语义变化时为 1，用法或解析错误时为 2。`anygit merge-driver` 把合并结果写入 `CURRENT`。干净合并退出码为 0，有冲突时为 1，I/O 或 `git merge-file` 错误时为 129。退出码 129 不会改当前文件。文本冲突写成 diff3 标记（`<<<<<<< ours`、`||||||| base`、`=======`、`>>>>>>> theirs`）。文件不会只留下 `ours` 一侧。二进制文件，以及含 NUL 字节的 UTF-16 文本，保留 `ours`，并且没有标记。`anygit new-adapter` 会写入骨架、测试和夹具。`anygit test-adapter` 运行一致性检查，失败时以非零状态退出。

适配器分层与路线图见 [docs/DESIGN.md](docs/DESIGN.md)。新增格式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

### 法律说明

具有约束力的规则见 [LEGAL.md](LEGAL.md)（英文）。该文件不是法律意见。产品名称只用来描述文件格式。Anygit 与这些名称的权利人没有附属、认可或赞助关系。

### 许可证

Apache License 2.0。见 [LICENSE](LICENSE)。
