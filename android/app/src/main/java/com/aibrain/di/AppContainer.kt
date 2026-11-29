package com.aibrain.di

import android.content.Context
import com.aibrain.BuildConfig
import com.aibrain.data.AIBrainApi
import com.aibrain.data.AIBrainRepository
import com.aibrain.data.NetworkStatus
import com.aibrain.data.PasskeyAuthenticator
import com.aibrain.data.SessionStore
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import okhttp3.MediaType.Companion.toMediaType
import java.util.concurrent.TimeUnit

class AppContainer(context: Context) {
    private val json = Json {
        ignoreUnknownKeys = true
        isLenient = false
        encodeDefaults = true
    }

    private val logging = HttpLoggingInterceptor().apply {
        level = HttpLoggingInterceptor.Level.NONE
    }

    private val httpClient = OkHttpClient.Builder()
        .addInterceptor(logging)
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .build()

    private val retrofit = Retrofit.Builder()
        .baseUrl(BuildConfig.API_BASE_URL)
        .client(httpClient)
        .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
        .build()

    val sessionStore = SessionStore(context)
    private val networkStatus = NetworkStatus(context)
    val api: AIBrainApi = retrofit.create(AIBrainApi::class.java)
    val passkeyAuthenticator = PasskeyAuthenticator(api, sessionStore)
    val repository = AIBrainRepository(
        api,
        sessionStore,
        httpClient,
        BuildConfig.API_BASE_URL,
        networkStatus.online,
    )
}
