from workflow_contract import step_block, workflow_text


def test_post_merge_notify_builds_mail_body_from_diff_and_guard_reports():
    text = workflow_text("post_merge_notify.yml")
    block = step_block(
        text,
        start="- id: mail_body",
        end="- name: Send merged msData mail",
    )

    assert "uv run python -m ms_data.reporting.build_update_mail_body" in block
    assert '--changed "true"' in block
    assert "--source-run-id" in block
    assert "--release-url" in block
    assert "--diff-path" in block
    assert "--rollback-guard-path" in block
    assert "--official-overrides-audit-path" in block
    # 別実行の検出結果は、データ更新時に保存した品質レポートから引き継ぐ。
    assert (
        '--atwiki-quality-path "${{ steps.report.outputs.atwiki_quality_path }}"'
        in block
    )
    assert '--html-out "$html_path"' in block
    send = text[text.index("- name: Send merged msData mail") :]
    assert '--html-body "${{ steps.mail_body.outputs.html_path }}"' in send
    # msData.json は添付せず、Release アセットのリンクを本文に載せる（約3.6MBの添付をやめる）。
    assert "--attach" not in send
    assert '--msdata-url "${{ steps.release.outputs.msdata_url }}"' in block
    release = step_block(text, start="- id: release", end="- id: mail_body")
    assert 'assets=("$SNAPSHOT_ASSET_PATH" "msData.json")' in release
    assert 'select(.name == "msData.json")' in release
    assert "msdata_url=${msdata_url}" in release


def test_data_update_no_change_mail_keeps_detection_and_guard_context_only():
    text = workflow_text("data_update.yml")
    block = step_block(
        text,
        start="- id: no_change_mail",
        end="- name: Send no-change mail",
    )

    assert "uv run python -m ms_data.reporting.build_update_mail_body" in block
    assert '--changed "false"' in block
    assert "--candidate-count" in block
    assert "--fast-path" in block
    assert "--age-coverage" in block
    assert "--fallback-reason" in block
    # 読み取り率の警告は detect-changed が実際に使ったしきい値で判定する。
    assert (
        '--min-age-coverage "${{ steps.detection.outputs.min_age_coverage }}"' in block
    )
    assert "--run-id" in block
    assert "--rollback-guard-path" in block
    assert "--official-overrides-audit-path" in block
    # 取得失敗が多い日に「要確認なし」と読まれないよう、品質レポートを渡す。
    assert '--atwiki-quality-path "${QUALITY_FILE}"' in block
    assert "--diff-path" not in block
    assert '--html-out "$html_path"' in block
    send = step_block(
        text,
        start="- name: Send no-change mail",
        end="- name: Ensure pull request labels",
    )
    assert '--html-body "${{ steps.no_change_mail.outputs.html_path }}"' in send


def test_no_change_success_mail_runs_after_snapshot_and_uploads():
    text = workflow_text("data_update.yml")
    send = text.index("- name: Send no-change mail")
    for step in (
        "Generate reports and snapshot",
        "Validate generated update reports",
        "Upload raw snapshot artifact",
        "Upload operational reports",
        "Upload atwiki quality report",
    ):
        assert text.index(f"- name: {step}") < send
    # 先行処理の失敗時はGitHub Actionsの暗黙のsuccess()で送信を抑止する。
    block = text[send : text.index("- name: Ensure pull request labels", send)]
    assert "always()" not in block
    assert "failure()" not in block
    assert "env.DRY_RUN != 'true'" in block


def test_partial_hold_mail_receives_detection_context():
    # 部分保留時は no-change メールが出ないため、読み取り率の警告をこちらで出す。
    block = step_block(
        workflow_text("data_update.yml"),
        start="- id: partial_hold_body",
        end="- id: partial_hold_mail",
    )
    for output in (
        "candidate_count",
        "fast_path",
        "age_coverage",
        "fallback_reason",
        "min_age_coverage",
    ):
        option = "--" + output.replace("_", "-")
        assert f'{option} "${{{{ steps.detection.outputs.{output} }}}}"' in block
