package org.biomodstack.mobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MainActivityBridgeTest {
    @Test
    fun allowedUpdaterOriginsMatchTauriAndLocalhostOriginsOnly() {
        assertEquals(
            setOf("https://tauri.localhost", "http://tauri.localhost", "https://localhost"),
            MainActivity.ALLOWED_UPDATER_ORIGINS,
        )
    }

    @Test
    fun parseUpdaterActionAcceptsExactAllowedSingleKeyPayloads() {
        assertEquals("getShellInfo", MainActivity.parseUpdaterAction("""{"action":"getShellInfo"}"""))
        assertEquals("checkForApkUpdate", MainActivity.parseUpdaterAction("""{"action":"checkForApkUpdate"}"""))
        assertEquals("installApkUpdate", MainActivity.parseUpdaterAction("""{"action":"installApkUpdate"}"""))
    }

    @Test
    fun parseUpdaterActionRejectsMalformedOversizedExtraKeysAndUnknownActions() {
        assertNull(MainActivity.parseUpdaterAction(""))
        assertNull(MainActivity.parseUpdaterAction("not-json"))
        assertNull(MainActivity.parseUpdaterAction("""{"action":"unknown"}"""))
        assertNull(MainActivity.parseUpdaterAction("""{"action":"getShellInfo","extra":true}"""))
        assertNull(MainActivity.parseUpdaterAction("""{"action":123}"""))
        assertNull(MainActivity.parseUpdaterAction("""{"other":"getShellInfo"}"""))
        val padded = """{"action":"getShellInfo"""" + " ".repeat(260) + "}"
        assertTrue(padded.length > 256)
        assertNull(MainActivity.parseUpdaterAction(padded))
    }
}
