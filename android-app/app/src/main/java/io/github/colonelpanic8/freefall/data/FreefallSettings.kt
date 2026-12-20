package io.github.colonelpanic8.freefall.data

import android.content.Context
import androidx.core.content.edit
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

enum class ThemeMode {
    SYSTEM,
    LIGHT,
    DARK,
}

enum class OverlayRestMode {
    BEAD,
    PILL,
}

data class SettingsSnapshot(
    val liveMic: Boolean = true,
    val effort: String = "low",
    val backends: List<String> = listOf("accessibility"),
    val floatingPill: Boolean = true,
    val restMode: OverlayRestMode = OverlayRestMode.BEAD,
    val tapFeedback: Boolean = true,
    val showInk: Boolean = true,
    val clearOnStop: Boolean = true,
    val themeMode: ThemeMode = ThemeMode.SYSTEM,
)

class FreefallSettings(
    context: Context,
) {
    private val prefs = context.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)
    private val mutable = MutableStateFlow(load())
    val state: StateFlow<SettingsSnapshot> = mutable.asStateFlow()

    val current: SettingsSnapshot get() = mutable.value

    fun setLiveMic(enabled: Boolean) {
        prefs.edit { putBoolean(KEY_LIVE_MIC, enabled) }
        mutable.value = mutable.value.copy(liveMic = enabled)
    }

    fun setEffort(effort: String) {
        if (effort !in EFFORTS) return
        prefs.edit { putString(KEY_EFFORT, effort) }
        mutable.value = mutable.value.copy(effort = effort)
    }

    fun setFloatingPill(enabled: Boolean) {
        prefs.edit { putBoolean(KEY_FLOATING_PILL, enabled) }
        mutable.value = mutable.value.copy(floatingPill = enabled)
    }

    fun setRestMode(mode: OverlayRestMode) {
        prefs.edit { putString(KEY_REST_MODE, mode.name) }
        mutable.value = mutable.value.copy(restMode = mode)
    }

    fun setTapFeedback(enabled: Boolean) {
        prefs.edit { putBoolean(KEY_TAP_FEEDBACK, enabled) }
        mutable.value = mutable.value.copy(tapFeedback = enabled)
    }

    fun setShowInk(enabled: Boolean) {
        prefs.edit { putBoolean(KEY_SHOW_INK, enabled) }
        mutable.value = mutable.value.copy(showInk = enabled)
    }

    fun setClearOnStop(enabled: Boolean) {
        prefs.edit { putBoolean(KEY_CLEAR_ON_STOP, enabled) }
        mutable.value = mutable.value.copy(clearOnStop = enabled)
    }

    fun setThemeMode(mode: ThemeMode) {
        prefs.edit { putString(KEY_THEME, mode.name) }
        mutable.value = mutable.value.copy(themeMode = mode)
    }

    /** Per-orientation HUD pill anchor stored as UI state, not portable config. */
    fun loadHudPosition(landscape: Boolean): Pair<Boolean, Float>? {
        val prefix = if (landscape) "hud_land_" else "hud_port_"
        if (!prefs.contains("${prefix}y")) return null
        return prefs.getBoolean("${prefix}right", true) to prefs.getFloat("${prefix}y", 0.16f).coerceIn(0f, 1f)
    }

    fun saveHudPosition(
        landscape: Boolean,
        dockRight: Boolean,
        yFraction: Float,
    ) {
        val prefix = if (landscape) "hud_land_" else "hud_port_"
        prefs.edit {
            putBoolean("${prefix}right", dockRight)
            putFloat("${prefix}y", yFraction.coerceIn(0f, 1f))
        }
    }

    private fun load(): SettingsSnapshot {
        val effort = prefs.getString(KEY_EFFORT, "low").orEmpty().takeIf { it in EFFORTS } ?: "low"
        val rest =
            runCatching { OverlayRestMode.valueOf(prefs.getString(KEY_REST_MODE, OverlayRestMode.BEAD.name).orEmpty()) }
                .getOrDefault(OverlayRestMode.BEAD)
        val theme =
            runCatching { ThemeMode.valueOf(prefs.getString(KEY_THEME, ThemeMode.SYSTEM.name).orEmpty()) }
                .getOrDefault(ThemeMode.SYSTEM)
        return SettingsSnapshot(
            liveMic = prefs.getBoolean(KEY_LIVE_MIC, true),
            effort = effort,
            floatingPill = prefs.getBoolean(KEY_FLOATING_PILL, true),
            restMode = rest,
            tapFeedback = prefs.getBoolean(KEY_TAP_FEEDBACK, true),
            showInk = prefs.getBoolean(KEY_SHOW_INK, true),
            clearOnStop = prefs.getBoolean(KEY_CLEAR_ON_STOP, true),
            themeMode = theme,
        )
    }

    companion object {
        val EFFORTS = listOf("none", "xlow", "low", "medium", "high")
        private const val FILE = "freefall.settings"
        private const val KEY_LIVE_MIC = "live_mic"
        private const val KEY_EFFORT = "effort"
        private const val KEY_FLOATING_PILL = "floating_pill"
        private const val KEY_REST_MODE = "rest_mode"
        private const val KEY_TAP_FEEDBACK = "tap_feedback"
        private const val KEY_SHOW_INK = "show_ink"
        private const val KEY_CLEAR_ON_STOP = "clear_on_stop"
        private const val KEY_THEME = "theme"
    }
}
