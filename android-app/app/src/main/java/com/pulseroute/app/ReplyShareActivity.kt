package com.pulseroute.app

import android.app.Activity
import android.app.RemoteInput
import android.content.Intent
import android.os.Bundle

/**
 * Receives the inline RemoteInput reply typed on the PulseRoute notification and
 * hands it to the user's messaging app through a share chooser.
 */
class ReplyShareActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val remoteResults = RemoteInput.getResultsFromIntent(intent)
        val inlineReply = remoteResults
            ?.getCharSequence(KEY_REPLY_TEXT)
            ?.toString()
            ?.trim()
            .orEmpty()
        val text = inlineReply.ifBlank { intent.getStringExtra(EXTRA_PREFILL).orEmpty().trim() }
        val decisionId = intent.getStringExtra(NotificationActionReceiver.EXTRA_DECISION_ID).orEmpty()
        if (decisionId.isNotBlank()) {
            DecisionNotifier.cancel(this, decisionId)
        }

        if (text.isBlank()) {
            finish()
            return
        }

        val shareIntent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
        }
        startActivity(Intent.createChooser(shareIntent, "답장 보내기"))
        finish()
    }

    companion object {
        const val KEY_REPLY_TEXT = "pulseroute_reply_text"
        const val EXTRA_PREFILL = "reply_prefill"
    }
}
