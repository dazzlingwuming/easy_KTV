package com.dazzlingwuming.easyktv

import android.content.Context
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.os.storage.StorageManager
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

data class KtvStorageVolume(
    val id: String,
    val displayName: String,
    val appFilesRoot: File,
    val primary: Boolean,
    val removable: Boolean,
    val mounted: Boolean,
    val writable: Boolean,
    val totalBytes: Long,
    val freeBytes: Long,
    val cachedSongCount: Int,
) {
    val mode: String
        get() = if (removable) "removable" else "internal-temporary"

    fun toJson(): JSONObject = JSONObject()
        .put("id", id)
        .put("displayName", displayName)
        .put("primary", primary)
        .put("removable", removable)
        .put("mounted", mounted)
        .put("writable", writable)
        .put("mode", mode)
        .put("totalBytes", totalBytes)
        .put("freeBytes", freeBytes)
        .put("cachedSongCount", cachedSongCount)
        .put("libraryPath", File(appFilesRoot, LIBRARY_DIRECTORY).absolutePath)

    companion object {
        const val LIBRARY_DIRECTORY = "library"
    }
}

data class KtvStorageSelection(
    val volumeId: String,
    val displayName: String,
    val appFilesRoot: File,
    val mode: String,
    val mounted: Boolean,
    val writable: Boolean,
    val removable: Boolean,
    val totalBytes: Long,
    val freeBytes: Long,
    val cachedSongCount: Int,
) {
    val libraryRoot: File
        get() = File(appFilesRoot, KtvStorageVolume.LIBRARY_DIRECTORY)

    fun toJson(): JSONObject = JSONObject()
        .put("volumeId", volumeId)
        .put("displayName", displayName)
        .put("mode", mode)
        .put("mounted", mounted)
        .put("writable", writable)
        .put("removable", removable)
        .put("totalBytes", totalBytes)
        .put("freeBytes", freeBytes)
        .put("cachedSongCount", cachedSongCount)
        .put("libraryPath", libraryRoot.absolutePath)
        .put("supportsKeepOnUninstall", Build.VERSION.SDK_INT >= 29)
}

/**
 * Resolves Android's app-specific directory on every attached storage volume.
 *
 * The chosen volume is persisted by UUID instead of array position: USB drive
 * ordering is not stable and silently switching libraries would be dangerous.
 */
object StorageCoordinator {
    private const val PREFERENCES = "easy_ktv_storage"
    private const val SELECTED_VOLUME_ID = "selected_volume_id"
    private const val SELECTED_VOLUME_PATH = "selected_volume_path"
    private const val SELECTED_VOLUME_NAME = "selected_volume_name"
    private const val PRIMARY_VOLUME_ID = "primary"
    private const val LIBRARY_MARKER = "easy-ktv-library.json"

    @Volatile
    private var applicationContext: Context? = null

    @JvmStatic
    fun initialize(context: Context) {
        applicationContext = context.applicationContext
    }

    fun listVolumes(context: Context): List<KtvStorageVolume> {
        initialize(context)
        val manager = context.getSystemService(StorageManager::class.java)
        return context.getExternalFilesDirs(null)
            .filterNotNull()
            .mapIndexed { index, directory ->
                val storageVolume = manager.getStorageVolume(directory)
                val primary = storageVolume?.isPrimary ?: (index == 0)
                val removable = storageVolume?.isRemovable ?: !primary
                val id = when {
                    primary -> PRIMARY_VOLUME_ID
                    !storageVolume?.uuid.isNullOrBlank() -> storageVolume?.uuid.orEmpty()
                    else -> "path-${stableKey(directory.absolutePath)}"
                }
                val state = Environment.getExternalStorageState(directory)
                val mounted = state == Environment.MEDIA_MOUNTED
                val writable = mounted && directory.isDirectory && directory.canWrite()
                val stats = runCatching { StatFs(directory.absolutePath) }.getOrNull()
                val library = File(directory, KtvStorageVolume.LIBRARY_DIRECTORY)
                val songCount = runCatching {
                    library.listFiles()
                        .orEmpty()
                        .count { child ->
                            child.isDirectory &&
                                !child.name.startsWith(".") &&
                                File(child, "manifest.json").isFile
                        }
                }.getOrDefault(0)
                KtvStorageVolume(
                    id = id,
                    displayName = storageVolume?.getDescription(context)
                        ?.takeIf { it.isNotBlank() }
                        ?: if (primary) "内置存储" else "外接存储",
                    appFilesRoot = directory,
                    primary = primary,
                    removable = removable,
                    mounted = mounted,
                    writable = writable,
                    totalBytes = stats?.totalBytes ?: 0L,
                    freeBytes = stats?.availableBytes ?: 0L,
                    cachedSongCount = songCount,
                )
            }
    }

    fun resolve(context: Context): KtvStorageSelection {
        initialize(context)
        val preferences = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        val configuredId = preferences.getString(SELECTED_VOLUME_ID, null)
        val volumes = listVolumes(context)
        val selected = if (configuredId.isNullOrBlank()) {
            volumes.firstOrNull { it.primary } ?: volumes.firstOrNull()
        } else {
            volumes.firstOrNull { it.id == configuredId }
        }
        if (selected != null) {
            preferences.edit()
                .putString(SELECTED_VOLUME_PATH, selected.appFilesRoot.absolutePath)
                .putString(SELECTED_VOLUME_NAME, selected.displayName)
                .apply()
            ensureLibraryMarker(selected)
            return selected.toSelection()
        }

        val rememberedPath = preferences.getString(SELECTED_VOLUME_PATH, null)
            ?.takeIf { it.isNotBlank() }
            ?: File(context.filesDir, "missing-external-storage").absolutePath
        return KtvStorageSelection(
            volumeId = configuredId ?: "missing",
            displayName = preferences.getString(
                SELECTED_VOLUME_NAME,
                "已选择的外接硬盘",
            ).orEmpty(),
            appFilesRoot = File(rememberedPath),
            mode = "offline",
            mounted = false,
            writable = false,
            removable = true,
            totalBytes = 0L,
            freeBytes = 0L,
            cachedSongCount = 0,
        )
    }

    @JvmStatic
    fun volumesJson(): String {
        val context = requireNotNull(applicationContext) {
            "StorageCoordinator has not been initialized"
        }
        val selected = resolve(context)
        val volumes = JSONArray()
        listVolumes(context).forEach { volumes.put(it.toJson()) }
        return JSONObject()
            .put("selectedVolumeId", selected.volumeId)
            .put("active", selected.toJson())
            .put("volumes", volumes)
            .toString()
    }

    @JvmStatic
    fun selectVolume(volumeId: String): String {
        val context = requireNotNull(applicationContext) {
            "StorageCoordinator has not been initialized"
        }
        val target = listVolumes(context).firstOrNull { it.id == volumeId }
            ?: return JSONObject()
                .put("ok", false)
                .put("message", "找不到所选存储设备")
                .toString()
        if (!target.mounted || !target.writable) {
            return JSONObject()
                .put("ok", false)
                .put("message", "所选存储设备当前不可写")
                .toString()
        }
        ensureLibraryMarker(target)
        val committed = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
            .edit()
            .putString(SELECTED_VOLUME_ID, target.id)
            .putString(SELECTED_VOLUME_PATH, target.appFilesRoot.absolutePath)
            .putString(SELECTED_VOLUME_NAME, target.displayName)
            .commit()
        if (!committed) {
            return JSONObject()
                .put("ok", false)
                .put("message", "无法持久化存储设备选择")
                .toString()
        }
        return JSONObject()
            .put("ok", true)
            .put("restartRequired", true)
            .put("selection", target.toSelection().toJson())
            .toString()
    }

    fun catalogKey(volumeId: String): String = stableKey(volumeId).take(16)

    private fun ensureLibraryMarker(volume: KtvStorageVolume) {
        if (!volume.mounted || !volume.writable) {
            return
        }
        val library = File(volume.appFilesRoot, KtvStorageVolume.LIBRARY_DIRECTORY)
        if (!library.isDirectory) {
            library.mkdirs()
        }
        val marker = File(volume.appFilesRoot, LIBRARY_MARKER)
        if (!marker.isFile) {
            runCatching {
                marker.writeText(
                    JSONObject()
                        .put("formatVersion", 1)
                        .put("volumeId", volume.id)
                        .put("libraryDirectory", KtvStorageVolume.LIBRARY_DIRECTORY)
                        .toString(2) + "\n",
                    Charsets.UTF_8,
                )
            }
        }
    }

    private fun KtvStorageVolume.toSelection(): KtvStorageSelection =
        KtvStorageSelection(
            volumeId = id,
            displayName = displayName,
            appFilesRoot = appFilesRoot,
            mode = mode,
            mounted = mounted,
            writable = writable,
            removable = removable,
            totalBytes = totalBytes,
            freeBytes = freeBytes,
            cachedSongCount = cachedSongCount,
        )

    private fun stableKey(value: String): String = MessageDigest
        .getInstance("SHA-256")
        .digest(value.toByteArray(Charsets.UTF_8))
        .joinToString("") { byte -> "%02x".format(byte.toInt() and 0xff) }
}
