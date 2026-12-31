package com.dazzlingwuming.easyktv

import android.content.Context
import java.io.File

data class RuntimePaths(
    val projectRoot: File,
    val webRoot: File,
    val mediaRoot: File,
    val catalogPath: File,
    val privateRoot: File,
    val separatorAssets: File,
    val storageStateFile: File,
)

object RuntimeAssetInstaller {
    private const val ASSET_VERSION = "5"

    fun install(context: Context): RuntimePaths {
        val projectRoot = File(context.filesDir, "easy-ktv-runtime")
        val webRoot = File(projectRoot, "web")
        val privateRoot = File(projectRoot, "private")
        val separatorAssets = File(projectRoot, "separator-assets")
        val catalogRoot = File(projectRoot, "catalog")
        val storage = StorageCoordinator.resolve(context)
        val mediaRoot = storage.libraryRoot
        val catalogPath = File(
            catalogRoot,
            "ktv-${StorageCoordinator.catalogKey(storage.volumeId)}.sqlite3",
        )
        val storageStateFile = File(projectRoot, "storage-state.json")

        listOf(projectRoot, privateRoot, separatorAssets, catalogRoot).forEach {
            check(it.isDirectory || it.mkdirs()) { "无法创建目录：$it" }
        }
        if (storage.mounted && storage.writable) {
            check(mediaRoot.isDirectory || mediaRoot.mkdirs()) {
                "无法创建曲库目录：$mediaRoot"
            }
        }
        storageStateFile.writeText(
            storage.toJson().toString(2) + "\n",
            Charsets.UTF_8,
        )

        @Suppress("DEPRECATION")
        val packageUpdateToken = context.packageManager
            .getPackageInfo(context.packageName, 0)
            .lastUpdateTime
            .toString()
        val webMarker = File(projectRoot, ".bundled-web-package-update")
        if (webMarker.readTextOrEmpty() != packageUpdateToken ||
            !File(webRoot, "index.html").isFile
        ) {
            replaceAssetTree(context, "web", webRoot)
            webMarker.writeText(packageUpdateToken, Charsets.UTF_8)
        }

        val legacyMarker = File(projectRoot, ".bundled-assets-version")
        val modelMarker = File(projectRoot, ".bundled-model-assets-version")
        val installedModelVersion = modelMarker.readTextOrEmpty()
            .ifEmpty { legacyMarker.readTextOrEmpty() }
        if (installedModelVersion != ASSET_VERSION ||
            !File(
                separatorAssets,
                "models/sherpa-onnx-spleeter-2stems-fp16/vocals.fp16.onnx",
            ).isFile
        ) {
            replaceAssetTree(context, "models", File(separatorAssets, "models"))
        }
        modelMarker.writeText(ASSET_VERSION, Charsets.UTF_8)

        return RuntimePaths(
            projectRoot = projectRoot,
            webRoot = webRoot,
            mediaRoot = mediaRoot,
            catalogPath = catalogPath,
            privateRoot = privateRoot,
            separatorAssets = separatorAssets,
            storageStateFile = storageStateFile,
        )
    }

    private fun replaceAssetTree(context: Context, assetRoot: String, target: File) {
        val staging = File(target.parentFile, ".${target.name}.installing")
        val backup = File(target.parentFile, ".${target.name}.previous")
        staging.deleteRecursively()
        backup.deleteRecursively()
        check(staging.mkdirs()) { "无法创建资源临时目录：$staging" }
        copyAssetTree(context, assetRoot, staging)

        if (target.exists()) {
            check(target.renameTo(backup)) { "无法备份旧资源目录：$target" }
        }
        if (!staging.renameTo(target)) {
            if (backup.exists()) {
                backup.renameTo(target)
            }
            error("无法发布资源目录：$target")
        }
        backup.deleteRecursively()
    }

    private fun copyAssetTree(context: Context, assetPath: String, destination: File) {
        val children = context.assets.list(assetPath).orEmpty()
        if (children.isEmpty()) {
            destination.parentFile?.mkdirs()
            context.assets.open(assetPath).use { input ->
                destination.outputStream().buffered().use { output ->
                    input.copyTo(output, bufferSize = 256 * 1024)
                }
            }
            return
        }

        check(destination.isDirectory || destination.mkdirs()) {
            "无法创建资源目录：$destination"
        }
        for (child in children) {
            copyAssetTree(
                context,
                "$assetPath/$child",
                File(destination, child),
            )
        }
    }

    private fun File.readTextOrEmpty(): String =
        runCatching { readText(Charsets.UTF_8).trim() }.getOrDefault("")
}
