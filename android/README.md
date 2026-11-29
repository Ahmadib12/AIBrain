# AIBrain Android

The Android client uses Kotlin, Jetpack Compose, Retrofit, Kotlin serialization,
AndroidX Security, and Navigation Compose.

Build configuration:

```bash
cd android
./gradlew testDebugUnitTest
```

Set a backend URL without putting credentials in source:

```bash
./gradlew assembleDebug -PAIBRAIN_API_BASE_URL=https://example.invalid/
```

The default URL is an invalid placeholder. This app does not contain provider
API keys or accept them from users. Authentication is bearer-token based and
memory/provider operations remain owner-authorized by the backend.
