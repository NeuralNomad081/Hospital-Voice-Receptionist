import './globals.css'

export const metadata = {
  title: 'Personal Assistant',
  description: 'Answers your calls and manages your calendar',
}

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>
        {children}
      </body>
    </html>
  )
}
