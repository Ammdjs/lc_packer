# LC打包 2.1.0-preview.5（源码预览）

LC打包是面向 Windows 64 位的安卓脚本打包工具，使用 Qt 6 / PySide6 图形界面，提供工程配置、LC 捕获、签名密钥管理、离线工具安装、环境检测和构建日志。

当前打包链路为：**MQ / MQB 工程资源 + 手机助手生成的 LC + 匹配的 APK 模板 → 重建、对齐、签名并验证 APK**。

**`main` 分支为 2.1.0-preview.5 预览版源码。** 捕获 LC 时可自动填入匹配的 MQ 脚本，详见[匹配规则](#捕获-lc-时如何匹配-mq-脚本)。如需直接运行，请下载 [2.0.1 稳定版](https://github.com/Ammdjs/lc_packer/releases/tag/v2.0.1)。

预览版保留原有 **16 个旧 `0a14` APK 模板**，新增第 17 个 **助手 4.6 官方候选模板 `assistant-46`**；默认仍使用 **510 Root 模板**。4.6 候选已能识别运行时与 EFLC 格式，但官方模板含占位 AppID 和空发布信息，当前会以“待配置发布信息”阻止构建，且设备未实测。格式识别不代表可以运行。手机助手需自行准备；常规打包仍使用手机助手 **3.7.2** 为同一工程生成的匹配旧 LC。程序尚未提供经过验证的独立源码自动编译入口。

## 下载与启动

从 [Releases](https://github.com/Ammdjs/lc_packer/releases) 下载 **稳定版 2.0.1 的 `LC-Packer-v2.0.1-full.zip` 完整发行包**，全部解压后双击根目录的 **`LC打包.exe`**。稳定版发行包已包含 Python 和 Qt 运行库，无需另行安装 Python 或 PySide6。下表前两项为 2.0.1 稳定版文件，包含 16 个旧模板，不包含预览版新增的 4.6 候选。

| 下载内容 | 包含内容 |
| --- | --- |
| `LC-Packer-v2.0.1-full.zip` | EXE、16 个内置模板、源码与说明、许可文件，以及 `tool-packages/` 中的四个工具包和 JDK 对应源码归档，可离线安装工具 |
| `LC-Packer-v2.0.1.exe` | 程序运行库和全部 16 个内置模板；不含外置 `tool-packages/`，离线安装工具请下载完整 ZIP |
| 仓库及 GitHub 自动生成的源码 ZIP | 对应分支或标签的源码与已纳入仓库的资源，不含工具安装原包，需自行构建 EXE |

请解压到可写目录。EXE 将 `local-config.json`、默认工作目录和输出目录保存在自身目录中。构建工作目录请使用英文路径；输出 APK 可以使用中文文件名。`start.cmd` 也可用于启动，源码运行方式见下文。

手机助手、私有工程、用户脚本和签名密钥不随发行包提供。

## 安装随包工具

进入“工具路径”页，点击 **“安装缺失工具 / 使用随包工具”**。程序校验本地包的大小与 SHA-256，再安装到程序目录下的 `tools/`；无需联网。可用“刷新状态”重新检查安装情况，安装过程中可点击“取消安装”；已成功安装的工具会保留。

| 工具 | 用途与必需场景 | 随包版本 | 默认位置 |
| --- | --- | --- | --- |
| Java / JDK 17 | `java` 运行 Apktool、apksigner，构建必需；同一 JDK 的 `keytool` 在新建签名密钥时必需 | Temurin 17.0.20.1+1 | `tools/jdk17/bin/java.exe`、`tools/jdk17/bin/keytool.exe` |
| Apktool | 解码模板并重建 APK，构建必需 | 3.0.3 | `tools/apktool/apktool.jar` |
| aapt | 读取 APK 包信息、资源和 ABI，构建校验必需 | Build-Tools 36.1.0 | `tools/android-build-tools/aapt.exe` |
| zipalign | 在签名前对齐 APK 内部文件，构建必需 | Build-Tools 36.1.0 | `tools/android-build-tools/zipalign.exe` |
| apksigner | 签名并验证 APK 签名，构建必需 | Build-Tools 36.1.0 | `tools/android-build-tools/lib/apksigner.jar` |
| ADB | 连接设备并检查设备状态、ABI；设备检测时必需，仅构建 APK 时可选 | Platform-Tools 37.0.1 | `tools/platform-tools/adb.exe` |

上述工具由 JDK、Apktool、Build-Tools 和 Platform-Tools 四个安装包提供。“工具路径”页的六个工具组和四项安装状态均显示用途、必需场景、随包版本与默认位置。

安装完成后，界面自动绑定六个工具路径，保存普通配置并重新运行环境检测。密码不会写入配置。也可手动选择已有工具；手机助手路径仍需自行选择。“刷新状态”按安装记录核对全部受管文件的大小和 SHA-256，缺失或损坏时可点击安装按钮修复。修复会将旧目录完整保留为 `tools/.lc-backup-*`，确认无用后可自行清理。

安装与状态刷新不修改系统环境变量或注册表，不启动 ADB，也不要求管理员权限；目标目录必须可写。JDK 对应源码位于 `tool-packages/OpenJDK17U-jdk-sources_17.0.20.1_1.tar.gz`，用于随包提供源码，无需安装或解压。工具来源和许可见 [第三方组件说明](THIRD_PARTY_NOTICES.md)。

## 使用前准备

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 64 位，建议 Windows 10 / 11 |
| 工程 | 自己的 MQ 脚本或 MQB 工程包，以及由同一工程生成的 LC |
| 手机助手 | 自行准备；当前已验证的旧 `0a14` LC 来自手机助手 3.7.2；4.6.0.403389 的文件版本识别与捕获入口不等于运行验证 |
| APK 模板 | 预览版共 17 个，原有 16 个旧模板保持不变，默认 510 Root；4.6 候选待配置发布信息；也可选择匹配的外部模板 |
| 通用工具 | 在“工具路径”页安装随包工具，或手动配置兼容工具 |
| 签名 | 自己的密钥库、实际别名及密码；也可在界面中新建 `.p12` 密钥库 |
| 设备 | ADB 用于设备检查；离线构建无需连接设备 |

原生 `.mq` 可直接导入，无需改后缀或手工压缩。程序会读取同目录、同名的 `.prop`、`.uip`、`.atc`；旁边其他脚本的文件不会混入。配套文件不存在时按缺省资源处理。已有 ZIP 格式 `.mqb` 仍可使用。

## 打包步骤

1. 在“工具路径”页安装随包工具或核对已有路径。请将构建工作目录设在完整路径不含中文的可写位置。
2. 在“打包配置”页，**MQ 脚本栏可先留空，捕获 LC 时自动填写**。也可手动选择 `.mq` 脚本或 `.mqb` 工程包。选择内置模板并阅读验证说明，或浏览匹配的外部模板。指定一个尚不存在的输出文件，填写应用名称、包名、版本及图标。修改应用名称时，输出 APK 文件名会同步更新，并保留原输出目录。
3. 在“编译与签名”页选择实际使用的手机助手 EXE，点击“开始捕获新 LC”。等构建日志显示助手同目录下的 `compile.lc` 监听路径，再到该助手调试要打包的工程。捕获后返回“打包配置”核对脚本路径。切换助手后请重新开始捕获。
4. 在“编译与签名”页选择自己的密钥库，填写实际别名并输入密码。新配置的默认别名为 `lcpacker`；新建密钥时，仓库密码至少为 6 位。
5. 点击“环境检测”，查看实际路径、版本、错误原因和修复建议，修复所有构建必需项。
6. 点击“构建签名 APK”，查看构建日志和输出结果。已有 APK 不会被覆盖。

### 捕获 LC 时如何匹配 MQ 脚本

程序只在所选手机助手 EXE 同目录的 `Script/` 及其子目录中查找。仅当本轮捕获期间只有一个有效的 `.mq` 新建或改写，且其写入时间在 `compile.lc` 写入前 5 秒内或与其相同，才尝试自动填写。匹配只比较文件元数据，无法证明源码归属，也不会自动选择未更新的旧脚本。请在构建前核对工程。

- **连续调试不同脚本**时，当前窗口上次自动填入的路径可随下一次捕获更新。
- **手选或从配置载入的工程**会保留。若检测到的脚本与已选 `.mq` 不同，程序会提示冲突，不会自动绑定新 LC。请核对工程后再捕获。
- **未匹配且工程栏为空**时，程序会保留刚捕获的 LC。回到“打包配置”，首次点击脚本栏旁的“选择…”补选对应工程即可沿用该 LC。之后切换工程会清空旧 LC 选择。

捕获器会比较 `compile.lc` 的修改时间、文件标识、大小和内容。助手再次写入相同内容时，只要能观察到这些信息中有一项变化，且连续两次读取结果稳定，就会保存新的独立副本。若已经调试完成且确认文件对应当前工程，可以直接选择“已编译 LC 文件”。

请备份签名密钥、别名和密码，后续更新同一应用需要使用同一密钥。“保存配置”和环境报告导出均不保存密码。环境报告对应一次配置快照，修改配置后需重新检测。

APK 生成、签名验证与设备运行是不同的验证阶段；构建成功不代表脚本已经在设备上运行成功。环境检测不改写所选文件；4.6 发布资源检查会在自有 ASCII 临时目录中暂存模板副本并在检查后清理。工具安装通过“工具路径”页单独执行。

## 模板与兼容性

**预览版将内置模板固定在 `LC打包.exe` 旁的 `lc_packer/assets/templates/` 目录。** 完整 ZIP 已包含 17 个模板，默认文件为 `root-510.apk`。单独使用 EXE 时，程序会按需从内嵌资源补齐缺失的模板。程序会核对文件大小和 SHA-256，遇到校验不符的同名文件会保留原件。请先把冲突文件移到其他目录，再重新选用内置模板。

保存配置时，程序记录内置模板相对于程序目录的路径。移动整个 LC 文件夹后，重新载入配置即可找到内置模板。旧配置中指向 `_MEI…` 临时目录的已知内置模板也会自动定位到当前目录。手动选择的外部模板保留原路径。

预览版的“打包配置”页提供以下 17 个模板，文件与说明见 [模板清单](lc_packer/data/templates_catalog.json)。原有 16 个旧模板保持不变。**暂停、自启、自运行、热更、免 ROOT、标准版、精简版和企业版等标签来自原模板文件名，不表示这些功能已完成运行验证。** 已清除示例更新地址，热更功能需自行配置和验证。

| 模板名称 | 标识 |
| --- | --- |
| 510 · 暂停/热更/不自启 · 支持雷电9（默认） | `root-510` |
| 501 · 暂停/自启/自运行 | `root-501-autostart-autorun` |
| 510 · 暂停/热更/不自启 | `root-510-standard` |
| 560 · 1668063481 | `root-560-1668063481` |
| 560 · 无开机自启 | `root-560-no-boot` |
| 标准版 · 开机自启/默认自启/热更 | `standard-boot-default-hot-update` |
| 标准版 · 开机自启/默认自启 | `standard-boot-default` |
| 标准版 · 开机自启/热更 | `standard-boot-hot-update` |
| 标准版 · 开机自启 | `standard-boot` |
| 标准版 · 免ROOT/开机自启/默认自启 | `standard-no-root-boot-default` |
| 标准版 · 免ROOT/开机自启 | `standard-no-root-boot` |
| 精简版 · 免ROOT | `lite-no-root` |
| 精简版 · 热更 | `lite-hot-update` |
| 精简版 | `lite` |
| 企业版 · 开机自启/默认自启 | `enterprise-boot-default` |
| 企业版 · 开机自启 | `enterprise-boot` |
| 助手 4.6 官方候选 · 待配置发布信息 / 设备未实测 | `assistant-46` |

- **默认 `root-510` 保留旧组合的设备验证记录**：手机助手 **3.7.2** 生成的旧 **`0a14` LC**、原 **510（支持雷电9）模板**及雷电 9 / Android 9 **Root 模拟器**。最近的同壳、同源码对照中，**EFLC 无响应，3.7.2 旧 LC 的变色循环成功**，因此旧 510 继续作为默认。该结果不能推广到其余 15 个旧模板、4.6 官方候选或其他设备；界面中的历史“已验证”范围以模板说明为准。
- 原有 16 个旧模板已清理样例工程的 LC、ATC、UI、属性和信息数据，清空示例更新 URL 与注入任务配置；原有 DEX、native 运行时及第三方授权组件配置保持原样，包括原有 RSA 配置常量。嵌套的 `assets/inject/test.apk` 作为必要运行组件保留；模板不包含用户签名私钥文件。
- 新增 `assistant-46` 来自手机助手 **4.6.0.403389** 随附的官方模板，保留原 SDK、DEX / native 代码与授权逻辑。运行时清单校验 **69 个代码容器及 11 个原生辅助程序，共 80 个可执行条目**，包括嵌套 APK 和 `assets/DaemonClient.zip`；清理示例工程数据时不删除或替换这些组件。
- 4.6 的属性资源读取器固定使用 GBK。构建时将有效 UTF-8 / GB18030 JSON 属性转为 ASCII 转义 JSON，保留中文等字段语义，避免乱码；原工程文件和旧版属性处理保持不变。
- 模板中的原包名、provider 和图标来自第三方模板本身。构建阶段按所填应用信息替换名称、包名、版本、相关身份字段及选定图标；模板用于 APK 重建，不作为独立应用运行。
- 旧 `0a14` 模板与 EFLC 的组合继续阻止构建；已识别的 4.6 运行时与旧 `0a14` LC 也会阻止构建。仅有相同 `eflc` 文件头、无法识别运行时的外部模板仍不受支持。
- **4.6 的格式识别与发布信息检查相互独立。** 官方候选中的 `elfin_appid` 为 `TEMP_ELFIN_APPID`，`elfin_appinfo` 为空，`pay_vsersion` 为 `TEMP_APPVERSION_NAME`。环境检测显示“待配置发布信息”，实际构建也会因发布资源未配置而阻断。更改 APK 包名、应用名称或显示版本不能补齐这些发布信息。需要等待或提供**合法且经过验证的 4.6 已发布模板**；工具不会伪造 AppID、发布信息或授权，也不修改授权校验。
- 发布资源字段完整性通过，只说明必要字段已配置，不能证明服务端授权有效或设备可运行。**4.6 官方候选设备未实测，当前不宣称已支持 4.6 脚本运行。**
- **Root 真机尚未实测**。非 Root 设备及其他 Android 版本的运行兼容性需自行验证。
- 默认 `root-510` 的 ABI 为 `armeabi-v7a`、`x86`；其他模板的实际 ABI 可在界面检查，不能添加模板没有的架构。原有 16 个模板为旧 `0a14` 格式，新增 4.6 候选识别为 EFLC 运行时；外部模板也需匹配 LC 格式和运行时版本。
- **预览版默认嵌入界面和附件。** 图形界面和命令行构建都会将工程中的 `.uip` 和 `.atc` 文件原样写入 APK，无需勾选或确认，也不会为此显示警告。自定义 UI、附件执行和插件运行尚未完成设备验证。
- 使用旧模板时，请将 `Import` 引用的文件放在所选插件 / 命令库目录中。4.6 候选暂不支持含 `Import` 依赖的工程。
- Windows `aapt` 对部分中文输入路径可能失败，程序会使用英文工作目录暂存资源。

## 从源码运行

在仓库根目录使用 Python 3.11 或更高版本：

```powershell
py -3 -m pip install -r requirements.txt
py -3 -m lc_packer gui
```

[config.example.json](config.example.json) 列出了配置字段。可复制为 `local-config.json` 后填写本机路径，也可在界面中设置并保存。手机助手、工程和签名密钥需自行提供；使用内置模板前请核对各自限制，4.6 候选仍受发布信息阻断。

图形界面之外，也可使用同一套服务的命令行入口：

```powershell
py -3 -m lc_packer tools-status
py -3 -m lc_packer install-tools --config local-config.json
py -3 -m lc_packer inspect "工程.mq"
py -3 -m lc_packer capture --config local-config.json --timeout 180
py -3 -m lc_packer doctor --config local-config.json --report environment-report.json
py -3 -m lc_packer build --config local-config.json
```

`install-tools` 和 `tools-status` 的 `--root` 可指定程序根目录，默认使用程序目录；安装包从该目录的 `tool-packages/` 读取，工具安装到其 `tools/` 下。`install-tools` 只有显式传入 `--config` 才保存工具路径；CLI 安装后可按上例单独运行 `doctor`。

`capture` 返回的 JSON 中，`path` 是新 LC 的路径，`source_path` 是匹配到的 MQ 脚本路径，未匹配时为 `null`。此命令不会自动写入配置。请核对工程，将 LC 路径写入 `compiled`，将对应的工程路径写入 `source`。

命令行构建从 `LC_PACKER_STORE_PASSWORD` 环境变量读取仓库密码；可交互终端也支持隐藏密码提示。独立私钥密码可通过 `LC_PACKER_KEY_PASSWORD` 提供。不要把密码写入命令参数或配置文件。检测报告导出要求使用尚不存在的文件名。

窗口版 EXE 的命令行输出需通过 `--log-file` 保存，例如：

```powershell
.\LC打包.exe --log-file tools-status.log tools-status
.\LC打包.exe --log-file install-tools.log install-tools --config local-config.json
.\LC打包.exe --log-file doctor.log doctor --config local-config.json --report environment-report.json
.\LC打包.exe --self-test self-test.json
```

`--self-test` 加载界面、检查内置模板并生成自检报告，不执行设备验证。日志及自检报告均不会覆盖已有文件。

## 开发与构建 EXE

Qt 界面定义位于 [lc_packer/ui/main_window.ui](lc_packer/ui/main_window.ui)，主题位于 [lc_packer/ui/style.qss](lc_packer/ui/style.qss)。可双击 `edit_ui.cmd` 用 Qt Designer 编辑；请保留已接线控件的 `objectName` 和类型。程序直接加载 `.ui`，无需生成 Python 界面代码。

在 Windows 64 位 Python 环境中取回工具包并构建：

```powershell
py -3 -m pip install -r requirements-build.txt
py -3 packaging/fetch_tool_packages.py
.\build_exe.ps1 -OutputDirectory dist\2.1.0-preview.5
```

取回脚本需要联网，按 [工具清单](lc_packer/data/tools_catalog.json) 从官方来源下载并严格校验锁定版本，生成保留完整 NOTICE 和版本信息的最小 SDK 工具包。仓库不保存这些工具原包。该步骤用于准备发行包；最终用户从完整 ZIP 安装工具无需联网。

以上命令仅在本地生成 `dist/2.1.0-preview.5/LC打包.exe`，内置 Python / Qt、界面资源、工具清单与 17 个模板；外置工具包位于程序根目录的 `tool-packages/`。完成版本和发布清单核对后，维护者可使用 `py -3 -m lc_packer.release --exe dist/2.1.0-preview.5/LC打包.exe` 制作本地归档，已有文件不会被覆盖。构建或归档不会将文件发布到 GitHub，也不表示预览已经正式发布。公开稳定版仍使用上文的 2.0.1 下载文件名。

发行内容由 [发布清单](packaging/release_manifest.json) 明确列出。Git 元数据、内部工作记录、缓存、本机配置、用户工程及签名密钥不纳入发行包。第三方组件及许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

运行自动化测试：

```powershell
py -3 -m unittest discover -s tests -v
```

测试覆盖工程读取、LC 捕获、资源映射、签名配置、离线工具安装、环境检测、命令行和 Qt 离屏界面；自动化测试不能替代具体模板与设备的运行验证。

版本变更见 [CHANGELOG](CHANGELOG.md)。
