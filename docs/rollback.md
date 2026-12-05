# 回滚手册

本手册适用于本地部署目录（worktree 或生产 checkout）。两种路径都要求先确认当前部署
目录、备份位置和 master 未被改动。

## 0. 回滚前固定现场

```powershell
cd <deploy-dir>
git status --short
git rev-parse HEAD
git tag --sort=-creatordate | Select-Object -First 5

.\deploy\status.ps1
.\deploy\backup.ps1
```

记录 head、最新 tag、备份目录；回滚期间不要删除备份。

## 1. 单次合入回滚（推荐）

适用：某次 PR/merge 引入问题，但其它提交要保留。

```powershell
cd <deploy-dir>
git fetch origin
git log --oneline --merges -10
# 确认要回滚的 merge commit，例如 abc1234
git revert -m 1 abc1234

# 如果 revert 有冲突：解决冲突后
git add <files>
git revert --continue

git diff abc1234^ abc1234
git rev-parse HEAD^{tree}
```

部署验证：

```powershell
.\deploy\stop.ps1
.\deploy\backup.ps1
.\deploy\start.ps1
Invoke-RestMethod http://127.0.0.1:8000/health
.\deploy\status.ps1
```

如果验证失败，再次 revert 该 revert：

```powershell
git revert HEAD
.\deploy\start.ps1
```

注意：`git revert -m 1` 只对 **merge commit** 有效；普通提交直接 `git revert <sha>`。

## 2. 硬回滚到上一个 tag

适用：当前部署整体不可用，需要回到已验证版本。**不要在 master 上 reset**；
在部署目录切临时分支或单独 checkout tag。

```powershell
cd <deploy-dir>
git fetch --tags
git tag --sort=-creatordate | Select-Object -First 5
$tag = "contracts-v0.4"   # 按上一步输出替换

.\deploy\stop.ps1
.\deploy\backup.ps1

git switch -c "rollback/$tag" $tag
# 或者：git checkout --detach $tag

git rev-parse HEAD
git rev-parse "$tag^{tree}"
```

重装/构建并启动：

```powershell
python -m pip install -e ".[dev]"
Push-Location web
npm ci
npm run build
Pop-Location

.\deploy\start.ps1 -SkipBuild
Invoke-RestMethod http://127.0.0.1:8000/health
.\deploy\status.ps1
```

如果 tag 版本仍失败，回到原分支：

```powershell
.\deploy\stop.ps1
git switch <original-branch>
.\deploy\start.ps1
```

若数据库结构也需回退，用备份恢复（见 `docs/deploy-ops.md` 恢复章节），不要在未备份时
对生产库执行迁移回退。

## 3. 演练记录（2026-12-06，本机）

演练只在临时 worktree `deploy-rollback-drill` 和临时分支进行，未修改 master。

### 3.1 模拟坏合入并 revert

```powershell
$tmp = "C:/Users/qiaozhilaoge/orca/workspaces/quant-system/deploy-rollback-drill"
git worktree add -b drill/bad-merge $tmp d7f910a
git -C $tmp switch -c drill/bad-feature
Set-Content "$tmp/docs/_rollback_drill_bad.txt" "simulated bad change"
git -C $tmp add docs/_rollback_drill_bad.txt
git -C $tmp commit -m "drill: simulated bad feature"
git -C $tmp switch drill/bad-merge
git -C $tmp merge --no-ff drill/bad-feature -m "drill: merge bad feature"
git -C $tmp revert -m 1 <merge_sha> --no-edit
```

实际输出（节选）：

```text
pre_tree=c52833e7a9c4bbbfe774e106fcf81d57ae19e80a
merged_tree=997607eb72d281ab82e273cb4f81897d22dd52fb
post_tree=c52833e7a9c4bbbfe774e106fcf81d57ae19e80a
pre_matches_post=True
HEAD=b598d475c39409d681354a2bf43d73bd0b2ecb6c
git diff d7f910a HEAD --name-status   # 无输出
```

结论：revert 后 `HEAD^{tree}` 与合入前树一致，工作树无差异。

### 3.2 tag 回滚分支

```powershell
git -C $tmp checkout -B rollback/contracts-v0.4 contracts-v0.4
git -C $tmp rev-parse "HEAD^{tree}"
git -C $tmp rev-parse "contracts-v0.4^{tree}"
```

实际输出：

```text
branch=rollback/contracts-v0.4
head=65fc8f4
tag=f859ab9
head_tree=e840fd5f5665c2cfa328ae9782f32472fb265784
tag_tree=e840fd5f5665c2cfa328ae9782f32472fb265784
```

结论：回滚分支树与 tag 树一致。`contracts-v0.4` 对应提交 `65fc8f4`（tag 对象 `f859ab9`）。

### 3.3 清理与 master 保护

```powershell
git -C $tmp branch -D rollback/contracts-v0.4
git -C $tmp branch -D drill/bad-feature
git worktree remove --force $tmp
git branch -D drill/bad-merge
git rev-parse --short master
```

实际输出：

```text
Deleted branch rollback/contracts-v0.4 (was 65fc8f4).
Deleted branch drill/bad-feature (was 2c88afe).
Deleted branch drill/bad-merge (was b598d47).
d7f910a
```

临时 worktree 和分支已删除；本地 `master` 仍为 `d7f910a`，未被演练触碰。

## 4. 回滚检查清单

- [ ] 已记录当前 head、tag、备份目录。
- [ ] 已停服并完成一次备份。
- [ ] 回滚后 `git diff <old> HEAD` 符合预期。
- [ ] `/health` 返回 `status=ok`，`status.ps1` 全部 running。
- [ ] 若涉及数据，已按 `restore-drill.ps1` 校验并保留证据。
- [ ] master 未被 reset；临时分支/worktree 已清理。
