import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

// 포트는 환경변수로 덮어쓴다. 병렬 worktree 에서 창마다 다른 포트를 써야
// 하기 때문이다 (창 A 3000/8000, 창 B 3001/8001 ...).
// strictPort 라 포트가 겹치면 조용히 옮겨가지 않고 즉시 실패한다 — 두 창이
// 같은 백엔드를 보고 있는 상태를 눈치 못 채는 것보다 낫다.
const FE_PORT = Number(process.env.PFP_FE_PORT ?? 3000)
const BE_PORT = Number(process.env.PFP_BE_PORT ?? 8000)

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: FE_PORT,
    host: '0.0.0.0',     // LAN 접근 허용
    strictPort: true,
    // HMR WebSocket: 브라우저가 페이지를 로드한 IP:port를 그대로 사용하도록 설정
    // LAN에서 접속할 때 'localhost'로 HMR이 연결을 시도해 빈 화면이 뜨는 버그 방지
    hmr: {
      clientPort: FE_PORT,  // 브라우저의 WS 연결 포트 = 페이지 서빙 포트와 동일
    },
    proxy: {
      // /api/* 를 백엔드로 중계 — LAN에서 포트 8000 직접 노출 불필요
      '/api': {
        target: `http://127.0.0.1:${BE_PORT}`,
        changeOrigin: true,
        timeout: 300000,   // 긴 API 응답(스캔 등) 타임아웃 방지
        proxyTimeout: 300000,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,    // 프로덕션 빌드 — 소스맵 비공개
    // scripts/postbuild.mjs 가 경로별 HTML 에 그 화면 묶음의 modulepreload 를 넣을 때 읽는다 (다 쓰면 지운다).
    manifest: true,
    rollupOptions: {
      // 두 페이지: 앱(index.html → 빌드 뒤 app.html)과 소개 페이지(landing.html → index.html).
      // 이름 바꾸기는 scripts/postbuild.mjs 가 한다. 소개 페이지는 앱 번들을 싣지 않는다.
      input: {
        app: path.resolve(__dirname, 'index.html'),
        landing: path.resolve(__dirname, 'landing.html'),
      },
      output: {
        // 청크 분리로 초기 로드 최적화.
        // 패키지 이름으로만 고른다(함수형). 예전 객체형({ charts: ['recharts'] })은 recharts 가 쓰는 react-dom·
        // scheduler 까지 charts 묶음에 넣어, 앱 셸이 어느 주소에서든 580KB 차트 묶음을 받았다(/privacy 포함).
        // 예전 vendor: ['react','react-dom'] 은 빈 1바이트 파일이었다. scripts/postbuild.mjs 가 앱 셸이
        // 차트 묶음을 부르면 빌드를 멈춘다.
        manualChunks(id) {
          // Vite 는 모듈 id 를 / 로 정규화한다 (Windows 에서도).
          const pkg = id.match(/\/node_modules\/((?:@[^/]+\/)?[^/]+)\//)?.[1]
          if (!pkg) return undefined
          if (/^(recharts|recharts-scale|victory-vendor|d3-.+|internmap|decimal\.js-light)$/.test(pkg)) return 'charts'
          // clsx 는 앱(lib/utils 의 cn)과 recharts 가 같이 쓴다 — 지정하지 않으면 charts 묶음으로 끌려가 앱 셸이 그 묶음을 부른다.
          if (/^(react|react-dom|scheduler|clsx)$/.test(pkg)) return 'react'
          if (pkg.startsWith('@tanstack/')) return 'query'
          if (pkg === 'firebase' || pkg.startsWith('@firebase/')) return 'firebase'
          return undefined
        },
      },
    },
  },
})
